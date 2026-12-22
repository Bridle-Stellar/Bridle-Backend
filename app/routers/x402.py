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

This relay never submits the x402 transfer and never sees it signed.
"""

from __future__ import annotations

import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk.strkey import StrKey

from app.config import Settings
from app.database import get_db
from app.deps import get_app_settings, get_policy_cache, get_soroban_client
from app.models import PaymentStatus, RejectionReason
from app.routers.relay import _decode_or_400, _log, _parse_amount, _rejection
from app.schemas import RelayPaymentResponse, X402AuthorizeRequest, X402AuthorizeResponse, X402Prepared, X402PrepareRequest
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


def _require_contract_asset(asset: str) -> None:
    if not StrKey.is_valid_contract(asset):
        raise HTTPException(status_code=400, detail="asset must be a SEP-41 token contract address (C...), as x402 requirements give it.")


@router.post(
    "/prepare",
    response_model=X402Prepared,
    responses={403: {"description": "Rejected by the local pre-check.", "model": RelayPaymentResponse}},
    summary="Pre-check an x402 payment and prepare what the agent signs",
)
async def prepare_x402(
    payload: X402PrepareRequest,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> X402Prepared:
    amount = _parse_amount(payload.amount)
    _require_contract_asset(payload.asset)
    resource_url = sanitize_resource_url(payload.resource)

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
            resource_url=resource_url,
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
    responses={403: {"description": "Rejected by policy (pre-check or the contract).", "model": RelayPaymentResponse}},
    summary="Check and record an x402 payment on-chain",
    description=(
        "Submits the agent-signed check_and_record_spend. On approval the spend is recorded on-chain and the agent may "
        "sign and send the x402 payment; this relay does not move the funds."
    ),
)
async def authorize_x402(
    payload: X402AuthorizeRequest,
    db: AsyncSession = Depends(get_db),
    client: SorobanContractClient = Depends(get_soroban_client),
    cache: PolicyStateCache = Depends(get_policy_cache),
    settings: Settings = Depends(get_app_settings),
) -> X402AuthorizeResponse:
    amount = _parse_amount(payload.amount)
    _require_contract_asset(payload.asset)

    decoded = _decode_or_400(payload.spend_auth_entry_xdr)
    expected = (
        settings.bridle_contract_id,
        CONTRACT_FN_CHECK_AND_RECORD_SPEND,
        [payload.agent_public_key, payload.pay_to, payload.asset, amount],
        payload.agent_public_key,
    )
    if (decoded.contract_id, decoded.function_name, decoded.args, decoded.authorizer) != expected:
        raise HTTPException(status_code=400, detail="Signed spend authorization does not match the declared payment.")

    resource_url = sanitize_resource_url(payload.resource)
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
            resource_url=resource_url,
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
            resource_url=resource_url,
        )
        raise _rejection(tx.id, RejectionReason.UPSTREAM_ERROR, message, payload.pay_to, payload.amount, payload.asset) from exc
    finally:
        cache.invalidate()

    if not authorization.authorized:
        message = authorization.reason or "Denied by on-chain policy check."
        tx = await _log(
            db, payload.agent_public_key, payload.pay_to, payload.asset, amount, PaymentStatus.REJECTED,
            RejectionReason.CHAIN_AUTHORIZATION_DENIED, message, contract_tx_hash=authorization.tx_hash or None,
            resource_url=resource_url,
        )  # fmt: skip
        raise _rejection(tx.id, RejectionReason.CHAIN_AUTHORIZATION_DENIED, message, payload.pay_to, payload.amount, payload.asset)

    tx = await _log(
        db, payload.agent_public_key, payload.pay_to, payload.asset, amount, PaymentStatus.APPROVED, None, X402_DETAIL,
        contract_tx_hash=authorization.tx_hash, resource_url=resource_url,
    )  # fmt: skip
    return X402AuthorizeResponse(
        status=PaymentStatus.APPROVED,
        transaction_id=tx.id,
        contract_tx_hash=authorization.tx_hash,
        spent_today=authorization.spent_today,
        remaining_today=authorization.remaining_today,
        resource_url=tx.resource_url,
    )
