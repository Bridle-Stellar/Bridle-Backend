"""
The payment interception endpoint — Bridle's core function.

Split into two calls because of Bridle Contract's confirmed auth model
(see app/schemas.py's module docstring and this repo's README, "Auth
model"): the agent must sign its own authorization for both
check_and_record_spend and the SEP-41 transfer, so there's an unavoidable
round trip to the agent's key holder between "here's what needs signing"
and "here's what I signed." The client SDK hides this behind one
`client.pay(...)` call.

  POST /relay/prepare  — declare a payment, get back unsigned entries to sign.
  POST /relay/submit   — submit the signed entries; this is where policy is
                         actually enforced and the transaction outcome is
                         decided and logged.

NOTE ON STATUS CODES: a policy violation is a client error (the request as
given cannot be authorized under current policy), so /relay/submit returns
403 Forbidden with a structured body — not a generic 500, and not 402
Payment Required (which would mean "no payment was attempted yet").
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings, get_policy_cache, get_soroban_client
from app.metrics import record_spend_decision
from app.models import PaymentStatus, RejectionReason, Transaction
from app.schemas import (
    PreparedPayment,
    RejectionDetail,
    RelayPaymentResponse,
    RelayPrepareRequest,
    RelaySubmitRequest,
)
from app.services.policy_cache import PolicyStateCache
from app.services.policy_service import precheck_payment
from app.services.soroban_client import (
    CONTRACT_FN_CHECK_AND_RECORD_SPEND,
    TOKEN_FN_TRANSFER,
    DecodedInvocation,
    SorobanCallError,
    SorobanContractClient,
    decode_invocation,
    resolve_token_contract_id,
)

logger = logging.getLogger("bridle.relay")

router = APIRouter(prefix="/relay", tags=["relay"])


@router.post(
    "/prepare",
    response_model=PreparedPayment,
    responses={
        403: {"description": "Payment rejected by policy.", "model": RelayPaymentResponse},
        502: {"description": "Soroban simulation failed."},
        504: {"description": "Timed out contacting Soroban RPC."},
    },
    summary="Prepare a guarded payment for signing",
    description=(
        "Runs the fast local policy pre-check and, if it passes, returns two unsigned Soroban "
        "authorization entries — one for check_and_record_spend, one for the SEP-41 transfer — "
        "for the agent to sign with its own key before calling /relay/submit. If the pre-check "
        "already fails, the attempt is logged and rejected here without touching the chain."
    ),
)
async def prepare_payment(
    payload: RelayPrepareRequest,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> PreparedPayment:
    amount = _parse_amount(payload.amount)
    token_contract_id = resolve_token_contract_id(payload.token, settings.network_passphrase)

    try:
        policy = await cache.get()
    except (TimeoutError, httpx.TimeoutException) as exc:
        logger.warning("Timed out reading policy during /relay/prepare: %s", exc)
        raise _rpc_timeout_error("preparing payment") from exc
    except SorobanCallError as exc:
        logger.exception("Failed to read policy during /relay/prepare")
        raise _simulation_failed_error("preparing payment", exc) from exc

    precheck = precheck_payment(policy, payload.destination, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR  # a failed pre-check always sets one
        tx = await _log(
            db, payload.agent_public_key, payload.destination, payload.token, amount, PaymentStatus.REJECTED, reason, precheck.message
        )
        raise _rejection(tx.id, reason, precheck.message, payload.destination, payload.amount, payload.token)

    try:
        spend_auth = await client.prepare_check_and_record_spend(payload.agent_public_key, payload.destination, token_contract_id, amount)
        transfer_auth = await client.prepare_transfer(payload.agent_public_key, payload.destination, token_contract_id, amount)
    except (TimeoutError, httpx.TimeoutException) as exc:
        logger.warning("Timed out preparing authorization entries: %s", exc)
        raise _rpc_timeout_error("preparing payment") from exc
    except SorobanCallError as exc:
        logger.exception("Failed to prepare authorization entries")
        raise _simulation_failed_error("preparing payment", exc) from exc

    return PreparedPayment(
        destination=payload.destination,
        amount=payload.amount,
        token=token_contract_id,
        network_passphrase=settings.network_passphrase,
        spend_auth_entry_xdr=spend_auth.entry_xdr,
        spend_valid_until_ledger=spend_auth.valid_until_ledger,
        transfer_auth_entry_xdr=transfer_auth.entry_xdr,
        transfer_valid_until_ledger=transfer_auth.valid_until_ledger,
    )


@router.post(
    "/submit",
    response_model=RelayPaymentResponse,
    responses={
        403: {"description": "Payment rejected by policy.", "model": RelayPaymentResponse},
        502: {"description": "Soroban simulation or transfer delivery failed."},
        504: {"description": "Timed out contacting Soroban RPC."},
    },
    summary="Submit a signed payment",
    description=(
        "Submits the agent-signed authorization entries from /relay/prepare. Checks them against "
        "on-chain policy via check_and_record_spend and, only if approved, submits the SEP-41 "
        "transfer. Every attempt is logged regardless of outcome."
    ),
)
async def submit_payment(
    payload: RelaySubmitRequest,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> RelayPaymentResponse:
    amount = _parse_amount(payload.amount)
    token_contract_id = resolve_token_contract_id(payload.token, settings.network_passphrase)

    spend_invocation = _decode_or_400(payload.spend_auth_entry_xdr)
    transfer_invocation = _decode_or_400(payload.transfer_auth_entry_xdr)
    _validate_spend_invocation(spend_invocation, payload, settings, token_contract_id, amount)
    _validate_transfer_invocation(transfer_invocation, payload, token_contract_id, amount)

    try:
        policy = await cache.get()
    except (TimeoutError, httpx.TimeoutException) as exc:
        logger.warning("Timed out reading policy during /relay/submit: %s", exc)
        raise _rpc_timeout_error("submitting payment") from exc
    except SorobanCallError as exc:
        logger.exception("Failed to read policy during /relay/submit")
        raise _simulation_failed_error("submitting payment", exc) from exc

    precheck = precheck_payment(policy, payload.destination, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR  # a failed pre-check always sets one
        tx = await _log(
            db, payload.agent_public_key, payload.destination, payload.token, amount, PaymentStatus.REJECTED, reason, precheck.message
        )
        raise _rejection(tx.id, reason, precheck.message, payload.destination, payload.amount, payload.token)

    try:
        authorization = await client.submit_check_and_record_spend(payload.spend_auth_entry_xdr)
    except (TimeoutError, httpx.TimeoutException) as exc:
        logger.warning("check_and_record_spend timed out: %s", exc)
        raise _rpc_timeout_error("submitting spend authorization") from exc
    except SorobanCallError as exc:
        logger.exception("check_and_record_spend submission failed")
        raise _simulation_failed_error("submitting spend authorization", exc) from exc

    cache.invalidate()

    if not authorization.authorized:
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.destination,
            payload.token,
            amount,
            PaymentStatus.REJECTED,
            RejectionReason.CHAIN_AUTHORIZATION_DENIED,
            authorization.reason or "Denied by on-chain policy check.",
            contract_tx_hash=authorization.tx_hash or None,
        )
        raise _rejection(
            tx.id, RejectionReason.CHAIN_AUTHORIZATION_DENIED, authorization.reason, payload.destination, payload.amount, payload.token
        )

    try:
        payment_hash = await client.submit_transfer(payload.transfer_auth_entry_xdr)
    except (TimeoutError, httpx.TimeoutException) as exc:
        logger.error("Payment authorized on-chain (tx %s) but transfer timed out: %s", authorization.tx_hash, exc)
        raise HTTPException(
            status_code=504,
            detail={
                "error": "transfer_timeout",
                "contract_tx_hash": authorization.tx_hash,
                "message": (
                    "Timed out submitting the token transfer after spend authorization. "
                    "No local transaction row was written; check on-chain status before retrying."
                ),
                "retryable": True,
            },
        ) from exc
    except SorobanCallError as exc:
        # The spend was already authorized and recorded on-chain; delivery
        # failed afterward. This is not a policy rejection — log it as
        # approved-but-undelivered so it's visible for manual follow-up.
        logger.error("Payment authorized on-chain but delivery failed: %s", exc)
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.destination,
            payload.token,
            amount,
            PaymentStatus.APPROVED,
            None,
            f"Authorized on-chain (tx {authorization.tx_hash}) but delivery failed: {exc}",
            contract_tx_hash=authorization.tx_hash,
        )
        raise HTTPException(
            status_code=502,
            detail={
                "transaction_id": tx.id,
                "message": "Payment was authorized on-chain but could not be delivered. See transaction log for details.",
            },
        ) from exc

    tx = await _log(
        db,
        payload.agent_public_key,
        payload.destination,
        payload.token,
        amount,
        PaymentStatus.APPROVED,
        None,
        None,
        contract_tx_hash=authorization.tx_hash,
        payment_tx_hash=payment_hash,
    )
    return RelayPaymentResponse(
        status=PaymentStatus.APPROVED,
        transaction_id=tx.id,
        destination=payload.destination,
        amount=payload.amount,
        token=payload.token,
        payment_tx_hash=payment_hash,
        contract_tx_hash=authorization.tx_hash,
        spent_today=authorization.spent_today,
        remaining_today=authorization.remaining_today,
    )


# -- validation -----------------------------------------------------------------


def _parse_amount(amount: str) -> int:
    try:
        value = int(amount)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"amount must be an integer string in the token's smallest unit, got {amount!r}"
        ) from exc
    if value <= 0:
        raise HTTPException(status_code=400, detail="amount must be positive")
    return value


def _decode_or_400(entry_xdr: str) -> DecodedInvocation:
    try:
        return decode_invocation(entry_xdr)
    except Exception as exc:  # noqa: BLE001 - any malformed XDR is a client error here
        raise HTTPException(status_code=400, detail=f"Could not decode authorization entry: {exc}") from exc


def _validate_spend_invocation(
    decoded: DecodedInvocation, payload: RelaySubmitRequest, settings: Settings, token_contract_id: str, amount: int
) -> None:
    expected = (
        settings.bridle_contract_id,
        CONTRACT_FN_CHECK_AND_RECORD_SPEND,
        [payload.agent_public_key, payload.destination, token_contract_id, amount],
        payload.agent_public_key,
    )
    actual = (decoded.contract_id, decoded.function_name, decoded.args, decoded.authorizer)
    if actual != expected:
        raise HTTPException(status_code=400, detail="Signed spend authorization does not match the declared payment.")


def _validate_transfer_invocation(decoded: DecodedInvocation, payload: RelaySubmitRequest, token_contract_id: str, amount: int) -> None:
    expected = (token_contract_id, TOKEN_FN_TRANSFER, [payload.agent_public_key, payload.destination, amount], payload.agent_public_key)
    actual = (decoded.contract_id, decoded.function_name, decoded.args, decoded.authorizer)
    if actual != expected:
        raise HTTPException(status_code=400, detail="Signed transfer authorization does not match the declared payment.")


# -- logging ----------------------------------------------------------------------


async def _log(
    db: AsyncSession,
    agent: str | None,
    destination: str,
    token: str,
    amount: int,
    status: PaymentStatus,
    reason: RejectionReason | None,
    detail: str | None,
    *,
    contract_tx_hash: str | None = None,
    payment_tx_hash: str | None = None,
) -> Transaction:
    tx = Transaction(
        agent=agent,
        destination=destination,
        token=token,
        amount=float(amount),
        status=status,
        rejection_reason=reason,
        detail=detail,
        contract_tx_hash=contract_tx_hash,
        payment_tx_hash=payment_tx_hash,
        source="relay",
    )
    db.add(tx)
    await db.commit()
    await db.refresh(tx)
    record_spend_decision(status.value, reason.value if reason else None)
    return tx


def _simulation_failed_error(stage: str, exc: SorobanCallError) -> HTTPException:
    return HTTPException(
        status_code=502,
        detail={
            "error": "simulation_failed",
            "message": f"Soroban simulation failed while {stage}: {exc}. No transaction was recorded; retry once the issue is resolved.",
            "retryable": True,
        },
    )


def _rpc_timeout_error(stage: str) -> HTTPException:
    return HTTPException(
        status_code=504,
        detail={
            "error": "rpc_timeout",
            "message": f"Timed out contacting Soroban RPC while {stage}. No transaction was recorded; safe to retry after a short backoff.",
            "retryable": True,
        },
    )


def _rejection(
    transaction_id: str, reason: RejectionReason, message: str | None, destination: str, amount: str, token: str
) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail=RelayPaymentResponse(
            status=PaymentStatus.REJECTED,
            transaction_id=transaction_id,
            destination=destination,
            amount=amount,
            token=token,
            rejection=RejectionDetail(reason=reason, message=message or "Payment rejected."),
        ).model_dump(mode="json"),
    )
