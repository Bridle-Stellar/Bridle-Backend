"""
x402 support: Bridle checks and records a payment on-chain, and the
x402-protected API's facilitator settles the transfer. See
docs/X402_DESIGN.md for the full flow and its trust model (a gate and an
on-chain record, not atomic enforcement).

  POST /relay/x402/prepare    local pre-check, then unsigned items to sign:
                              the check_and_record_spend entry and the x402
                              payment transaction (transfer entry unsigned)
  POST /relay/x402/authorize  submit the signed check_and_record_spend; the
                              contract approves and records, or rejects
  POST /relay/x402/settlement report the facilitator's settlement tx hash
                              for an approved x402 payment

This relay never submits the x402 transfer and never sees it signed.
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk.strkey import StrKey

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings, get_policy_cache, get_soroban_client
from app.models import PaymentStatus, RejectionReason, Transaction
from app.routers.relay import _decode_or_400, _log, _parse_amount, _rejection
from app.schemas import (
    RelayPaymentResponse,
    TransactionOut,
    X402AuthorizeRequest,
    X402AuthorizeResponse,
    X402Prepared,
    X402PrepareRequest,
    X402SettlementRequest,
)
from app.services.policy_cache import PolicyStateCache
from app.services.policy_service import precheck_payment
from app.services.soroban_client import CONTRACT_FN_CHECK_AND_RECORD_SPEND, SorobanCallError, SorobanContractClient

logger = logging.getLogger("bridle.x402")

router = APIRouter(prefix="/relay/x402", tags=["x402"])

X402_DETAIL = "x402: spend authorized and recorded on-chain; the transfer is settled by the API's facilitator, not by this relay."

_SENSITIVE_QUERY_SUBSTRINGS = (
    "token",
    "secret",
    "key",
    "auth",
    "pass",
    "pwd",
    "sig",
    "session",
    "jwt",
    "bearer",
    "cred",
)


def sanitize_resource_url(url: str | None) -> str | None:
    """Strip credentials, fragments, and secret-bearing query params from a resource URL."""
    if url is None:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    parts = urlsplit(cleaned)
    netloc = parts.netloc.rsplit("@", 1)[-1] if "@" in parts.netloc else parts.netloc
    safe_params = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not any(s in k.lower() for s in _SENSITIVE_QUERY_SUBSTRINGS)
    ]
    query = urlencode(safe_params, doseq=True)
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


_TX_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _require_contract_asset(asset: str) -> None:
    if not StrKey.is_valid_contract(asset):
        raise HTTPException(status_code=400, detail="asset must be a SEP-41 token contract address (C...), as x402 requirements give it.")


def _normalize_settlement_tx_hash(value: str | None) -> str | None:
    if value is None:
        return None
    if not _TX_HASH_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail="settlement_tx_hash must be a 64-character hexadecimal Stellar transaction hash.")
    return value.lower()


@router.post(
    "/prepare",
    response_model=X402Prepared,
    responses={
        400: {"description": "Invalid amount or non-contract asset address."},
        403: {"description": "Rejected by the local pre-check.", "model": RelayPaymentResponse},
        502: {"description": "Soroban RPC failed while preparing x402 entries."},
    },
    summary="Pre-check an x402 payment and prepare what the agent signs",
    description=(
        "Runs the local policy pre-check and prepares both the unsigned check_and_record_spend "
        "authorization entry and the unsigned x402 payment transaction for the agent to inspect and sign."
    ),
)
async def prepare_x402(
    payload: X402PrepareRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> X402Prepared:
    amount = _parse_amount(payload.amount)
    _require_contract_asset(payload.asset)
    resource_url = sanitize_resource_url(payload.resource)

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

    precheck = precheck_payment(await cache.get(), payload.pay_to, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.pay_to,
            payload.asset,
            amount,
            PaymentStatus.REJECTED,
            reason,
            precheck.message,
            idempotency_key=payload.idempotency_key,
        )
        raise _rejection(tx.id, reason, precheck.message, payload.pay_to, payload.amount, payload.asset)

    try:
        spend = await client.prepare_check_and_record_spend(payload.agent_public_key, payload.pay_to, payload.asset, amount)
        payment = await client.prepare_x402_payment(
            payload.agent_public_key, payload.pay_to, payload.asset, amount, payload.max_timeout_seconds
        )
    except SorobanCallError as exc:
        logger.exception("Failed to prepare x402 payment")
        raise HTTPException(status_code=502, detail=f"Could not prepare payment: {exc}") from exc

    app_state = getattr(request.app.state, "x402_gates", None)
    if app_state is not None:
        app_state.add((payload.agent_public_key, payload.pay_to, payload.asset, amount))

    return X402Prepared(
        network_passphrase=settings.network_passphrase,
        spend_auth_entry_xdr=spend.entry_xdr,
        spend_valid_until_ledger=spend.valid_until_ledger,
        payment_transaction_xdr=payment.transaction_xdr,
        payment_auth_entry_xdr=payment.entry_xdr,
        payment_valid_until_ledger=payment.valid_until_ledger,
    )


@router.post(
    "/authorize",
    response_model=X402AuthorizeResponse,
    responses={
        400: {"description": "Invalid amount, asset, XDR, or authorization mismatch."},
        403: {"description": "Rejected by policy (pre-check or the contract).", "model": RelayPaymentResponse},
    },
    summary="Check and record an x402 payment on-chain",
    description=(
        "Submits the agent-signed check_and_record_spend. On approval the spend is recorded on-chain and the agent may "
        "sign and send the x402 payment; this relay does not move the funds. A matching /prepare gate is required."
    ),
)
async def authorize_x402(
    payload: X402AuthorizeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> X402AuthorizeResponse:
    amount = _parse_amount(payload.amount)
    _require_contract_asset(payload.asset)
    settlement_tx_hash = _normalize_settlement_tx_hash(payload.settlement_tx_hash)

    decoded = _decode_or_400(payload.spend_auth_entry_xdr)
    expected = (
        settings.bridle_contract_id,
        CONTRACT_FN_CHECK_AND_RECORD_SPEND,
        [payload.agent_public_key, payload.pay_to, payload.asset, amount],
        payload.agent_public_key,
    )
    if (decoded.contract_id, decoded.function_name, decoded.args, decoded.authorizer) != expected:
        raise HTTPException(status_code=400, detail="Signed spend authorization does not match the declared payment.")

    gate = (payload.agent_public_key, payload.pay_to, payload.asset, amount)
    gates = getattr(request.app.state, "x402_gates", None)
    if gates is None or gate not in gates:
        raise HTTPException(status_code=400, detail="x402 payment was not prepared by the relay.")
    gates.remove(gate)

    precheck = precheck_payment(await cache.get(), payload.pay_to, amount)
    if not precheck.approved:
        reason = precheck.reason or RejectionReason.UPSTREAM_ERROR
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.pay_to,
            payload.asset,
            amount,
            PaymentStatus.REJECTED,
            reason,
            precheck.message,
            idempotency_key=payload.idempotency_key,
        )
        raise _rejection(tx.id, reason, precheck.message, payload.pay_to, payload.amount, payload.asset)

    try:
        authorization = await client.submit_check_and_record_spend(payload.spend_auth_entry_xdr)
    except SorobanCallError as exc:
        logger.exception("check_and_record_spend submission failed (x402)")
        message = "Could not reach the policy contract."
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.pay_to,
            payload.asset,
            amount,
            PaymentStatus.REJECTED,
            RejectionReason.UPSTREAM_ERROR,
            message,
            idempotency_key=payload.idempotency_key,
        )
        raise _rejection(tx.id, RejectionReason.UPSTREAM_ERROR, message, payload.pay_to, payload.amount, payload.asset) from exc
    finally:
        cache.invalidate()

    if not authorization.authorized:
        message = authorization.reason or "Denied by on-chain policy check."
        tx = await _log(
            db,
            payload.agent_public_key,
            payload.pay_to,
            payload.asset,
            amount,
            PaymentStatus.REJECTED,
            RejectionReason.CHAIN_AUTHORIZATION_DENIED,
            message,
            contract_tx_hash=authorization.tx_hash or None,
            idempotency_key=payload.idempotency_key,
        )  # fmt: skip
        raise _rejection(tx.id, RejectionReason.CHAIN_AUTHORIZATION_DENIED, message, payload.pay_to, payload.amount, payload.asset)

    tx = await _log(
        db,
        payload.agent_public_key,
        payload.pay_to,
        payload.asset,
        amount,
        PaymentStatus.APPROVED,
        None,
        X402_DETAIL,
        contract_tx_hash=authorization.tx_hash,
        idempotency_key=payload.idempotency_key,
    )  # fmt: skip
    return X402AuthorizeResponse(
        status=PaymentStatus.APPROVED,
        transaction_id=tx.id,
        contract_tx_hash=authorization.tx_hash,
        settlement_tx_hash=settlement_tx_hash,
        spent_today=authorization.spent_today,
        remaining_today=authorization.remaining_today,
        resource_url=tx.resource_url,
    )


@router.post(
    "/settlement",
    response_model=TransactionOut,
    responses={404: {"description": "No transaction with that ID."}},
    summary="Record the settlement transaction hash of an approved x402 payment",
    description=(
        "Reports the Stellar transaction hash of the x402 settlement back to Bridle after the paid API's facilitator "
        "settles the transfer. Only approved transactions are accepted; the format must be a 64-character hex hash."
    ),
)
async def record_settlement(
    payload: X402SettlementRequest,
    db: AsyncSession = Depends(get_db),
) -> TransactionOut:
    settlement_tx_hash = _normalize_settlement_tx_hash(payload.settlement_tx_hash)
    tx = await db.get(Transaction, payload.transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if tx.status != PaymentStatus.APPROVED:
        raise HTTPException(status_code=400, detail="Only approved transactions can record a settlement transaction hash.")
    if tx.settlement_tx_hash is not None and settlement_tx_hash is not None and tx.settlement_tx_hash != settlement_tx_hash:
        raise HTTPException(status_code=409, detail="A different settlement transaction hash is already recorded for this transaction.")
    if settlement_tx_hash is not None and tx.settlement_tx_hash != settlement_tx_hash:
        tx.settlement_tx_hash = settlement_tx_hash
        await db.commit()
        await db.refresh(tx)
    return TransactionOut.model_validate(tx)
