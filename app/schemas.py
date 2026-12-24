"""
Pydantic request/response models.

These double as the OpenAPI schema (FastAPI generates /docs from them), so
field descriptions here are user-facing documentation, not just comments.
"""

import unicodedata
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models import AGENT_LABEL_MAX_LENGTH, PaymentStatus, RejectionReason

# ---------------------------------------------------------------------------
# The payment relay: a two-step, x402-*inspired* exchange
# ---------------------------------------------------------------------------
# Bridle Contract's confirmed auth model requires the *agent's own key* to
# authorize both check_and_record_spend and the SEP-41 transfer that follows
# it (see this repo's README, "Auth model"). Neither call can be satisfied
# by a plain JSON payment request the way a classic x402 "pay the amount
# owed" flow works — the agent has to sign a Soroban authorization entry
# for each invocation before this backend can submit anything.
#
# So the exchange is two calls instead of one:
#   1. POST /relay/prepare  — declare the payment; get back two *unsigned*
#      authorization entries (one for check_and_record_spend, one for the
#      transfer) for the agent to sign with its own key.
#   2. POST /relay/submit   — send the *signed* entries back; this backend
#      submits check_and_record_spend first, and only if it's approved,
#      submits the transfer, exactly matching Bridle Contract's documented
#      "the relayer performs the actual transfer once check_and_record_spend
#      returns Approved" sequencing.
# The client SDK (sdk/bridle_sdk) does both calls and the signing in
# between as a single `client.pay(...)`.


class RelayPrepareRequest(BaseModel):
    agent_public_key: str = Field(description="Stellar address (G...) of the registered agent making this payment.")
    destination: str = Field(description="Destination Stellar address (G...) receiving funds.")
    amount: str = Field(description="Amount to pay, as a decimal string in the token's smallest unit.")
    token: str = Field(description="Asset identifier: 'native' for XLM, or a Soroban SEP-41 token contract ID.")
    resource: str | None = Field(default=None, description="Optional identifier of what's being paid for, for logging.")
    idempotency_key: str | None = Field(
        default=None,
        description=(
            "Optional unique identifier for this payment attempt. "
            "Using the same idempotency key for multiple requests with the same parameters "
            "will return the same transaction ID without double-recording the payment. "
            "This enables idempotent payment requests to prevent duplicates from concurrent requests."
        ),
    )


class RejectionDetail(BaseModel):
    reason: RejectionReason = Field(description="Machine-readable rule that was violated.")
    message: str = Field(description="Human-readable explanation, safe to show to a developer.")


class PreparedPayment(BaseModel):
    """Everything the agent needs to sign before this payment can be submitted."""

    destination: str
    amount: str
    token: str = Field(description="The resolved SEP-41 token contract ID (native XLM's Stellar Asset Contract, if token was 'native').")
    network_passphrase: str
    spend_auth_entry_xdr: str = Field(
        description="Unsigned authorization entry for check_and_record_spend. Sign with stellar_sdk.auth.authorize_entry()."
    )
    spend_valid_until_ledger: int
    transfer_auth_entry_xdr: str = Field(description="Unsigned authorization entry for the SEP-41 transfer. Sign the same way.")
    transfer_valid_until_ledger: int


class RelaySubmitRequest(BaseModel):
    agent_public_key: str
    destination: str
    amount: str
    token: str = Field(
        description="Same token identifier passed to /relay/prepare ('native' or a contract ID) — this backend re-resolves it."
    )
    resource: str | None = None
    spend_auth_entry_xdr: str = Field(description="The signed version of the entry returned by /relay/prepare.")
    transfer_auth_entry_xdr: str = Field(description="The signed version of the entry returned by /relay/prepare.")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional unique identifier matching the /relay/prepare request. Used for idempotent requests.",
    )


class RelayPaymentResponse(BaseModel):
    """Result of a submitted relay attempt. `status` is always present; the rest depends on outcome."""

    status: PaymentStatus
    transaction_id: str = Field(description="ID of the log row for this attempt (see /transactions/{id}).")
    destination: str
    amount: str
    token: str

    rejection: RejectionDetail | None = Field(default=None, description="Present only when status is 'rejected'.")
    payment_tx_hash: str | None = Field(default=None, description="Stellar tx hash of the submitted transfer, once confirmed.")
    contract_tx_hash: str | None = Field(default=None, description="Tx hash of the on-chain check_and_record_spend call.")
    spent_today: float | None = Field(
        default=None, description="Total spend for the current UTC day, per the contract, after this payment."
    )
    remaining_today: float | None = Field(default=None, description="Remaining daily budget after this payment.")


# ---------------------------------------------------------------------------
# x402 authorization (see docs/X402_DESIGN.md)
# ---------------------------------------------------------------------------
# For paying an x402-protected API: Bridle checks and records the spend
# on-chain, and the transfer itself is settled by the API's facilitator,
# not by this relay.


class X402PrepareRequest(BaseModel):
    agent_public_key: str = Field(description="Stellar address (G...) of the registered agent paying.")
    pay_to: str = Field(description="`payTo` from the x402 payment requirement.")
    amount: str = Field(
        pattern=r"^[1-9][0-9]*$",
        max_length=78,
        description="`amount` from the x402 payment requirement, in the asset's smallest unit.",
    )
    asset: str = Field(description="`asset` from the x402 payment requirement: a SEP-41 token contract address (C...).")
    max_timeout_seconds: int = Field(
        default=60, ge=1, le=3600, description="`maxTimeoutSeconds` from the requirement; bounds the payment entry's lifetime."
    )
    resource: str | None = Field(default=None, description="The URL being paid for, for the log.")
    idempotency_key: str | None = Field(
        default=None,
        description=(
            "Optional unique identifier for this payment attempt. "
            "Using the same idempotency key for multiple requests with the same parameters "
            "will return the same transaction ID without double-recording the payment. "
            "This enables idempotent payment requests to prevent duplicates from concurrent requests."
        ),
    )


class X402Prepared(BaseModel):
    network_passphrase: str
    spend_auth_entry_xdr: str = Field(description="Unsigned check_and_record_spend entry. Sign it and send it to /relay/x402/authorize.")
    spend_valid_until_ledger: int
    payment_transaction_xdr: str = Field(
        description="Unsigned TransactionEnvelope for the x402 payload: one transfer(agent, pay_to, amount) on asset. Sign only its auth entry, and only after /relay/x402/authorize approves."
    )
    payment_auth_entry_xdr: str = Field(description="The unsigned auth entry inside payment_transaction_xdr.")
    payment_valid_until_ledger: int


class X402AuthorizeRequest(BaseModel):
    agent_public_key: str
    pay_to: str
    amount: str = Field(pattern=r"^[1-9][0-9]*$", max_length=78)
    asset: str
    resource: AnyHttpUrl | None = Field(default=None, max_length=2048)
    spend_auth_entry_xdr: str = Field(description="The signed check_and_record_spend entry from /relay/x402/prepare.")
    idempotency_key: str | None = Field(
        default=None,
        description="Optional unique identifier matching the /relay/x402/prepare request. Used for idempotent requests.",
    )


class X402AuthorizeResponse(BaseModel):
    status: PaymentStatus
    transaction_id: str = Field(description="Log row for this attempt (see /transactions/{id}).")
    contract_tx_hash: str | None = Field(
        default=None, description="Tx hash of the on-chain check_and_record_spend call that recorded this spend."
    )
    settlement_tx_hash: str | None = Field(
        default=None, description="Tx hash of the x402 settlement transaction, once reported by the client."
    )
    spent_today: float | None = None
    remaining_today: float | None = None
    resource_url: str | None = Field(default=None, description="Sanitized URL of the x402 resource paid for (query secrets stripped).")


class X402SettlementRequest(BaseModel):
    transaction_id: str = Field(description="The approved transaction row returned by /relay/x402/authorize.")
    settlement_tx_hash: str | None = Field(
        default=None,
        description="Stellar tx hash (64 hex characters) of the x402 settlement transaction reported by the facilitator.",
    )


# ---------------------------------------------------------------------------
# Transaction log API
# ---------------------------------------------------------------------------


class TransactionOut(BaseModel):
    id: str
    agent: str | None
    agent_label: str | None = Field(default=None, description="Optional server-side display label for the agent.")
    destination: str
    token: str
    amount: str = Field(description="Amount in the token's smallest unit, as a decimal string (exact).")
    status: PaymentStatus
    rejection_reason: RejectionReason | None
    detail: str | None
    payment_tx_hash: str | None
    contract_tx_hash: str | None
    idempotency_key: str | None
    source: Literal["relay", "sync"]
    created_at: datetime

    model_config = {"from_attributes": True}

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_as_string(cls, value):
        # Stored as exact integer (stroops). Serialize as string to avoid
        # JSON float precision loss for values > 2^53.
        if value is None:
            return value
        return str(int(value))


class AgentLabelRequest(BaseModel):
    label: str = Field(min_length=1, max_length=AGENT_LABEL_MAX_LENGTH, description="Human-readable agent label.")

    @field_validator("label", mode="before")
    @classmethod
    def sanitize_label(cls, value: object) -> object:
        if isinstance(value, str):
            if len(value) > AGENT_LABEL_MAX_LENGTH:
                raise ValueError(f"Label must be at most {AGENT_LABEL_MAX_LENGTH} characters.")
            value = "".join(char for char in value.strip() if unicodedata.category(char) not in {"Cc", "Cf"})
        return value


class AgentLabelOut(BaseModel):
    agent: str
    label: str


class Page(BaseModel):
    """Generic cursor-free pagination envelope, consistent across list endpoints."""

    items: list
    total: int = Field(description="Total rows matching the filter, independent of page size.")
    limit: int
    offset: int


class TransactionPage(Page):
    items: list[TransactionOut]


class SpendSummary(BaseModel):
    period_start: datetime = Field(description="Start of the current UTC day.")
    period_end: datetime = Field(description="End of the current UTC day.")
    token: str
    total_spent: str = Field(description="spent_today, per the contract's get_spend_status(), as a decimal string (exact).")
    cap: str = Field(description="daily_cap, per the contract's get_policy(), as a decimal string (exact).")
    remaining: str = Field(description="remaining_today, per the contract's get_spend_status(), as a decimal string (exact).")


class DestinationSpend(BaseModel):
    destination: str
    total_spent: str = Field(description="Total approved spend to this destination, as a decimal string (exact).")
    payment_count: int


class StatsBucket(BaseModel):
    period_start: datetime
    approved_count: int
    rejected_count: int
    approved_amount: str = Field(description="Sum of approved amounts in this bucket, as a decimal string (exact).")


class StatsResponse(BaseModel):
    by_destination: list[DestinationSpend]
    over_time: list[StatsBucket]


# ---------------------------------------------------------------------------
# Policy read (GET /policy)
# ---------------------------------------------------------------------------
# A read-only serialization of the contract's own get_policy() and
# get_spend_status(); no field here is computed by this backend except
# `fetched_at`. Amounts are integers in the token's smallest unit.


class AllowlistEntryOut(BaseModel):
    destination: str = Field(description="Approved destination address (G... or C...).")
    category: str = Field(description="Category tag the owner gave this destination, e.g. 'compute'.")


class PolicyResponse(BaseModel):
    owner: str = Field(description="Address of the policy owner, the only key that can change policy.")
    agents: list[str] = Field(description="Registered agent addresses allowed to request spends.")
    token: str = Field(description="SEP-41 contract ID of the token this policy governs.")
    daily_cap: int = Field(description="Maximum total spend per UTC day, in the token's smallest unit.")
    per_call_max: int = Field(description="Maximum amount of any single spend, in the token's smallest unit.")
    kill_switch_active: bool = Field(description="True while all spending is halted. Read with ?fresh=true before relying on it.")
    allowlist: list[AllowlistEntryOut] = Field(description="Every destination spends may go to.")
    spent_today: int = Field(description="Total approved spend in the current UTC day, per get_spend_status().")
    remaining_today: int = Field(
        description="daily_cap minus spent_today, per get_spend_status(). Can be negative if the cap was lowered below today's spend."
    )
    period_start: datetime = Field(description="Start (00:00 UTC) of the day spent_today covers.")
    fetched_at: datetime = Field(
        description="When this backend read these values from the chain (UTC). Older than now by at most the cache TTL unless ?fresh=true."
    )


class PolicyUnavailableDetail(BaseModel):
    error: Literal["policy_unavailable"] = "policy_unavailable"
    message: str


class PolicyUnavailableResponse(BaseModel):
    detail: PolicyUnavailableDetail


class PreviewSpendRequest(BaseModel):
    agent_public_key: str = Field(description="Stellar address (G...) of the agent whose spend is being simulated.")
    destination: str = Field(description="Destination Stellar address (G... or C...) to check.")
    amount: str = Field(description="Amount to simulate, as a decimal string in the token's smallest unit.")
    token: str = Field(default="native", description="Asset identifier: 'native' for XLM, or a Soroban SEP-41 token contract ID.")

    model_config = {
        "json_schema_extra": {
            "example": {
                "agent_public_key": "GAGENTEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXA",
                "destination": "GDESTEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMP",
                "amount": "1000000",
                "token": "native",
            }
        }
    }


class PreviewSpendResponse(BaseModel):
    outcome: Literal["approved", "rejected"] = Field(description="Whether the contract would approve or reject this spend.")
    reason: str | None = Field(
        default=None,
        description="Contract RejectReason variant name when outcome is 'rejected' (e.g. 'ExceedsPerCallMax').",
    )
    spent_today: int | None = Field(default=None, description="Projected spent_today if approved.")
    remaining_today: int | None = Field(default=None, description="Projected remaining_today if approved.")

    model_config = {
        "json_schema_extra": {
            "example": {
                "outcome": "rejected",
                "reason": "ExceedsPerCallMax",
                "spent_today": None,
                "remaining_today": None,
            }
        }
    }


# ---------------------------------------------------------------------------
# Policy write proxy
# ---------------------------------------------------------------------------
# All owner-only contract calls. Built with the owner as the transaction's
# source account, so the owner's own wallet (e.g. Freighter) signing the
# returned transaction satisfies both the classic envelope signature and
# the contract's owner.require_auth() in one step — see
# app/services/soroban_client.py:build_owner_invocation_xdr.


class UnsignedTransactionEnvelope(BaseModel):
    xdr: str = Field(description="Base64-encoded unsigned TransactionEnvelope XDR.")
    network_passphrase: str
    description: str = Field(description="Human-readable summary of what this transaction does.")


class OwnerActionRequest(BaseModel):
    owner_public_key: str = Field(description="Public key (G...) of the policy owner's wallet that will sign this transaction.")


class SetDailyCapRequest(OwnerActionRequest):
    daily_cap: str = Field(description="New daily spend cap, as a decimal string in the token's smallest unit.")


class SetPerCallMaxRequest(OwnerActionRequest):
    per_call_max: str = Field(description="New per-call maximum, as a decimal string in the token's smallest unit.")


class AddAllowlistEntryRequest(OwnerActionRequest):
    destination: str = Field(description="Stellar address to approve.")
    category: str = Field(
        pattern=r"^[A-Za-z0-9_]{1,32}$",
        description="Category tag, e.g. 'compute', 'data', 'api'. Stored on-chain as a Soroban Symbol: 1-32 chars of a-z, A-Z, 0-9, _.",
    )


class RemoveAllowlistEntryRequest(OwnerActionRequest):
    destination: str = Field(description="Stellar address to revoke.")


class AddAgentRequest(OwnerActionRequest):
    agent: str = Field(description="Stellar address of the agent to register.")


class RemoveAgentRequest(OwnerActionRequest):
    agent: str = Field(description="Stellar address of the agent to deregister. Refused on-chain if it's the last remaining agent.")


class KillSwitchRequest(OwnerActionRequest):
    active: bool = Field(description="True to halt all spending immediately; false to resume normal policy checks.")


class TransferOwnershipRequest(OwnerActionRequest):
    new_owner: str = Field(description="Stellar address of the proposed new owner. Takes effect only once they call accept_ownership.")


class AcceptOwnershipRequest(BaseModel):
    pending_owner_public_key: str = Field(
        description="Public key of the pending owner accepting the transfer — this wallet signs the returned transaction."
    )


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------


class ReadinessCheck(BaseModel):
    model_config = {"extra": "allow"}  # checks add their own details, e.g. contract_id

    ok: bool
    error: str | None = Field(default=None, description="Why the check failed. Absent when ok.")


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, ReadinessCheck] = Field(description="One entry per dependency: database, rpc, contract.")


class VersionResponse(BaseModel):
    version: str = Field(description="Application version.")
    commit_sha: str | None = Field(
        default=None,
        description="Git commit SHA of the running build (from GIT_COMMIT_SHA), or null if unset.",
    )
    python_version: str = Field(description="Python runtime version.")
