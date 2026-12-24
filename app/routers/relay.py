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
                         decided and logged. Accepts ?dry_run=true to simulate
                         without submitting or logging.

NOTE ON STATUS CODES: a policy violation is a client error (the request as
given cannot be authorized under current policy), so /relay/submit returns
403 Forbidden with a structured body — not a generic 500, and not 402
Payment Required (which would mean "no payment was attempted yet").
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings, get_policy_cache, get_soroban_client
from app.metrics import record_spend_decision
from app.models import IdempotencyRecord, PaymentStatus, RejectionReason, Transaction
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

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
_MAX_IDEMPOTENCY_KEY_LENGTH = 255


@router.post(
    "/prepare",
    response_model=PreparedPayment,
    responses={
        403: {"description": "Payment rejected by policy.", "model": RelayPaymentResponse},
        409: {"description": "Idempotency-Key reused with a different request body."},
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
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> PreparedPayment | JSONResponse:
    idem_key = _normalize_idempotency_key(idempotency_key)
    request_hash = _hash_request_payload(payload) if idem_key else ""
    if idem_key:
        cached = await _lookup_idempotency(db, idem_key, "/relay/prepare", request_hash)
        if cached is not None:
            return cached

    amount = _parse_amount(payload.amount)
    token_contract_id = resolve_token_contract_id(payload.token, settings.network_passphrase)

    # Check for existing transaction with same idempotency key
    if payload.idempotency_key:
        existing = await db.get(Transaction, payload.idempotency_key)
        if existing:
            # Return the existing transaction details without re-processing
            raise _rejection(
                existing.id,
                existing.rejection_reason,
                existing.detail,
                existing.destination,
                str(int(existing.amount)),
                existing.token,
            )

    policy = await cache.get()
    precheck = precheck_payment(policy, payload.destination, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR  # a failed pre-check always sets one
        tx = await _log(
            db, payload.agent_public_key, payload.destination, payload.token, amount, PaymentStatus.REJECTED, reason, precheck.message
        )
        exc = _rejection(tx.id, reason, precheck.message, payload.destination, payload.amount, payload.token)
        if idem_key:
            await _store_idempotency(
                db, idem_key, "/relay/prepare", request_hash, exc.status_code, {"detail": exc.detail}, settings.idempotency_ttl_seconds
            )
        raise exc

    async def _prepare_entries():
        spend_auth = await client.prepare_check_and_record_spend(payload.agent_public_key, payload.destination, token_contract_id, amount)
        transfer_auth = await client.prepare_transfer(payload.agent_public_key, payload.destination, token_contract_id, amount)
        return spend_auth, transfer_auth

    try:
        spend_auth, transfer_auth = await asyncio.wait_for(_prepare_entries(), timeout=settings.request_timeout_seconds)
    except TimeoutError as exc:
        logger.warning("Timed out preparing authorization entries after %ss", settings.request_timeout_seconds)
        raise _upstream_failure(
            504,
            "relay_rpc_timeout",
            f"Timed out preparing the payment after {settings.request_timeout_seconds:g}s; nothing was signed or "
            "recorded. Check Soroban RPC health and retry in a few seconds.",
        ) from exc
    except SorobanCallError as exc:
        logger.exception("Failed to prepare authorization entries")
        raise _upstream_failure(
            502,
            "relay_simulation_failed",
            f"Could not prepare payment: {exc}. Nothing was signed or recorded; check Soroban RPC health and retry.",
        ) from exc

    response = PreparedPayment(
        destination=payload.destination,
        amount=payload.amount,
        token=token_contract_id,
        network_passphrase=settings.network_passphrase,
        spend_auth_entry_xdr=spend_auth.entry_xdr,
        spend_valid_until_ledger=spend_auth.valid_until_ledger,
        transfer_auth_entry_xdr=transfer_auth.entry_xdr,
        transfer_valid_until_ledger=transfer_auth.valid_until_ledger,
    )
    if idem_key:
        await _store_idempotency(
            db, idem_key, "/relay/prepare", request_hash, 200, response.model_dump(mode="json"), settings.idempotency_ttl_seconds
        )
    return response


@router.post(
    "/submit",
    response_model=RelayPaymentResponse,
    responses={
        403: {"description": "Payment rejected by policy.", "model": RelayPaymentResponse},
        409: {"description": "Idempotency-Key reused with a different request body."},
    },
    summary="Submit a signed payment",
    description=(
        "Submits the agent-signed authorization entries from /relay/prepare. Checks them against "
        "on-chain policy via check_and_record_spend and, only if approved, submits the SEP-41 "
        "transfer. Every attempt is logged regardless of outcome. Pass ?dry_run=true to simulate "
        "the full flow without submitting to the chain or creating a log entry."
    ),
)
async def submit_payment(
    payload: RelaySubmitRequest,
    idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> RelayPaymentResponse | JSONResponse:
    idem_key = _normalize_idempotency_key(idempotency_key)
    request_hash = _hash_request_payload(payload) if idem_key else ""
    if idem_key:
        cached = await _lookup_idempotency(db, idem_key, "/relay/submit", request_hash)
        if cached is not None:
            return cached

    amount = _parse_amount(payload.amount)
    token_contract_id = resolve_token_contract_id(payload.token, settings.network_passphrase)

    spend_invocation = _decode_or_400(payload.spend_auth_entry_xdr)
    transfer_invocation = _decode_or_400(payload.transfer_auth_entry_xdr)
    _validate_spend_invocation(spend_invocation, payload, settings, token_contract_id, amount)
    _validate_transfer_invocation(transfer_invocation, payload, token_contract_id, amount)

    policy = await cache.get()
    precheck = precheck_payment(policy, payload.destination, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR  # a failed pre-check always sets one
        # Log rejection even in dry-run, since it's a client error detected before chain interaction
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.destination,
            payload.token,
            amount,
            PaymentStatus.REJECTED,
            reason,
            precheck.message,
            idempotency_key=payload.idempotency_key,
        )
        exc = _rejection(tx.id, reason, precheck.message, payload.destination, payload.amount, payload.token)
        if idem_key:
            await _store_idempotency(
                db, idem_key, "/relay/submit", request_hash, exc.status_code, {"detail": exc.detail}, settings.idempotency_ttl_seconds
            )
        raise exc

    # Dry-run: skip chain submissions and logging, return simulated approval
    if dry_run:
        return RelayPaymentResponse(
            status=PaymentStatus.APPROVED,
            transaction_id="",  # dry-run, no transaction logged
            destination=payload.destination,
            amount=payload.amount,
            token=payload.token,
            dry_run=True,
            spent_today=policy.spent_today + amount,
            remaining_today=policy.daily_cap - (policy.spent_today + amount),
        )

    try:
        authorization = await asyncio.wait_for(
            client.submit_check_and_record_spend(payload.spend_auth_entry_xdr),
            timeout=settings.request_timeout_seconds,
        )
    except TimeoutError as exc:
        logger.warning("check_and_record_spend submission timed out after %ss", settings.request_timeout_seconds)
        raise _upstream_failure(
            504,
            "relay_rpc_timeout",
            f"Timed out submitting the payment after {settings.request_timeout_seconds:g}s; no spend was recorded. "
            "Check Soroban RPC health and retry in a few seconds.",
        ) from exc
    except SorobanCallError as exc:
        logger.exception("check_and_record_spend submission failed")
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.destination,
            payload.token,
            amount,
            PaymentStatus.REJECTED,
            RejectionReason.UPSTREAM_ERROR,
            "Could not reach the policy contract.",
            idempotency_key=payload.idempotency_key,
        )
        raise _rejection(
            tx.id,
            RejectionReason.UPSTREAM_ERROR,
            "Could not reach the policy contract.",
            payload.destination,
            payload.amount,
            payload.token,
        ) from exc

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
            idempotency_key=payload.idempotency_key,
        )
        rejection_exc = _rejection(
            tx.id, RejectionReason.CHAIN_AUTHORIZATION_DENIED, authorization.reason, payload.destination, payload.amount, payload.token
        )
        if idem_key:
            await _store_idempotency(
                db,
                idem_key,
                "/relay/submit",
                request_hash,
                rejection_exc.status_code,
                {"detail": rejection_exc.detail},
                settings.idempotency_ttl_seconds,
            )
        raise rejection_exc

    try:
        payment_hash = await asyncio.wait_for(
            client.submit_transfer(payload.transfer_auth_entry_xdr),
            timeout=settings.request_timeout_seconds,
        )
    except (SorobanCallError, TimeoutError) as exc:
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
            idempotency_key=payload.idempotency_key,
        )
        raise HTTPException(
            status_code=502,
            detail={
                "error": "relay_delivery_failed",
                "transaction_id": tx.id,
                "message": "Payment was authorized on-chain but could not be delivered. Check the transaction log "
                "and Soroban RPC health before retrying; do not retry blindly.",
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
        idempotency_key=payload.idempotency_key,
    )
    response = RelayPaymentResponse(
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
    if idem_key:
        await _store_idempotency(
            db, idem_key, "/relay/submit", request_hash, 200, response.model_dump(mode="json"), settings.idempotency_ttl_seconds
        )
    return response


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
    idempotency_key: str | None = None,
) -> Transaction:
    tx = Transaction(
        id=idempotency_key,
        agent=agent,
        destination=destination,
        token=token,
        amount=int(amount),
        status=status,
        rejection_reason=reason,
        detail=detail,
        contract_tx_hash=contract_tx_hash,
        payment_tx_hash=payment_tx_hash,
        settlement_tx_hash=settlement_tx_hash,
        source="relay",
    )
    db.add(tx)
    await db.commit()
    await db.refresh(tx)
    record_spend_decision(status.value, reason.value if reason else None)
    return tx


def _upstream_failure(status_code: int, error: str, message: str) -> HTTPException:
    """A clear, structured failure for a relay/RPC error that wrote no row."""
    return HTTPException(status_code=status_code, detail={"error": error, "message": message})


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


# -- idempotency ------------------------------------------------------------------


def _normalize_idempotency_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        return None
    if len(key) > _MAX_IDEMPOTENCY_KEY_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"{IDEMPOTENCY_KEY_HEADER} must be at most {_MAX_IDEMPOTENCY_KEY_LENGTH} characters.",
        )
    return key


def _hash_request_payload(payload: BaseModel) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def cleanup_expired_idempotency_keys(db: AsyncSession, now: datetime | None = None) -> int:
    """Delete idempotency records whose retention window has elapsed."""
    cutoff = now or datetime.now(timezone.utc)
    result = await db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.expires_at <= cutoff))
    await db.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def _lookup_idempotency(db: AsyncSession, key: str, endpoint: str, request_hash: str) -> JSONResponse | None:
    await cleanup_expired_idempotency_keys(db)
    record = await db.get(IdempotencyRecord, (key, endpoint))
    if record is None:
        return None
    if record.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used with a different request body.",
        )
    return JSONResponse(status_code=record.status_code, content=json.loads(record.response_body))


async def _store_idempotency(
    db: AsyncSession,
    key: str,
    endpoint: str,
    request_hash: str,
    status_code: int,
    body: dict[str, Any],
    ttl_seconds: float,
) -> None:
    now = datetime.now(timezone.utc)
    record = IdempotencyRecord(
        key=key,
        endpoint=endpoint,
        request_hash=request_hash,
        status_code=status_code,
        response_body=json.dumps(body),
        created_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
    )
    db.add(record)
    await db.commit()
