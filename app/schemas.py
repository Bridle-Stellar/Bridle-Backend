"""
Pydantic request/response models.

These double as the OpenAPI schema (FastAPI generates /docs from them), so
field descriptions here are user-facing documentation, not just comments.
"""

import unicodedata
from typing import Annotated
from datetime import datetime
from typing import Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.models import AGENT_LABEL_MAX_LENGTH, PaymentStatus, RejectionReason

_EXAMPLE_AGENT = "GCPV6J54IAAW7YKYF23KOEVGIHXEU5UH4LRCB3KTPECGXLPCDWGXLL5M"
_EXAMPLE_OWNER = "GD4IDHGFDQAOSFCXLXAK5FDNI5GHKLDZJEEC6Z7O5J5IMP3G5ATJ6OX4"
_EXAMPLE_DEST = "GD57XJTA237YNXWO6N3PAJKLZPIDKV77OJK7OCCFHVOZAOC6WQJ5OMDP"
_EXAMPLE_TOKEN_CONTRACT = "CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC"
_EXAMPLE_XDR = "AAAAAgAAAAB42oBundlePlaceholderXDR=="
_EXAMPLE_TX_HASH = "9c4d7e2a1b0f6e5d4c3b2a190876543210fedcba9876543210abcdef12345678"
_EXAMPLE_PASSPHRASE = "Test SDF Network ; September 2015"
_EXAMPLE_TS_START = "2026-10-08T00:00:00Z"
_EXAMPLE_TS_FETCHED = "2026-10-08T15:30:00Z"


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
    """Structured explanation of why a payment was rejected by policy or upstream checks."""

    reason: RejectionReason = Field(
        description="Machine-readable rule that was violated.",
        examples=[RejectionReason.DAILY_CAP_EXCEEDED],
    )
    message: str = Field(
        description="Human-readable explanation, safe to show to a developer.",
        examples=["Daily spend cap exceeded."],
    )


class PreparedPayment(BaseModel):
    """Everything the agent needs to sign before this payment can be submitted."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "destination": _EXAMPLE_DEST,
                    "amount": "1000000",
                    "token": _EXAMPLE_TOKEN_CONTRACT,
                    "network_passphrase": _EXAMPLE_PASSPHRASE,
                    "spend_auth_entry_xdr": _EXAMPLE_XDR,
                    "spend_valid_until_ledger": 123456,
                    "transfer_auth_entry_xdr": _EXAMPLE_XDR,
                    "transfer_valid_until_ledger": 123456,
                }
            ]
        }
    )

    destination: str = Field(description="Destination Stellar address (G...) receiving funds.", examples=[_EXAMPLE_DEST])
    amount: str = Field(description="Amount to pay, as a decimal string in the token's smallest unit.", examples=["1000000"])
    token: str = Field(
        description="The resolved SEP-41 token contract ID (native XLM's Stellar Asset Contract, if token was 'native').",
        examples=[_EXAMPLE_TOKEN_CONTRACT],
    )
    network_passphrase: str = Field(
        description="Stellar/Soroban network passphrase these authorization entries are bound to.",
        examples=[_EXAMPLE_PASSPHRASE],
    )
    spend_auth_entry_xdr: str = Field(
        description="Unsigned authorization entry for check_and_record_spend. Sign with stellar_sdk.auth.authorize_entry().",
        examples=[_EXAMPLE_XDR],
    )
    spend_valid_until_ledger: int = Field(description="Ledger sequence number until which the spend auth entry remains valid.", examples=[123456])
    transfer_auth_entry_xdr: str = Field(
        description="Unsigned authorization entry for the SEP-41 transfer. Sign the same way.",
        examples=[_EXAMPLE_XDR],
    )
    transfer_valid_until_ledger: int = Field(
        description="Ledger sequence number until which the transfer auth entry remains valid.",
        examples=[123456],
    )


class RelaySubmitRequest(BaseModel):
    """Request body for step 2 of a guarded payment (`POST /relay/submit`)."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "agent_public_key": _EXAMPLE_AGENT,
                    "destination": _EXAMPLE_DEST,
                    "amount": "1000000",
                    "token": "native",
                    "resource": "https://api.example.com/v1/inference",
                    "spend_auth_entry_xdr": _EXAMPLE_XDR,
                    "transfer_auth_entry_xdr": _EXAMPLE_XDR,
                }
            ]
        }
    )

    agent_public_key: str = Field(
        description="Stellar address (G...) of the registered agent authorizing this payment.",
        examples=[_EXAMPLE_AGENT],
    )
    destination: str = Field(
        description="Destination Stellar address (G...) receiving funds.",
        examples=[_EXAMPLE_DEST],
    )
    amount: str = Field(
        description="Amount to pay, as a decimal string in the token's smallest unit.",
        examples=["1000000"],
    )
    token: str = Field(
        description="Same token identifier passed to /relay/prepare ('native' or a contract ID) — this backend re-resolves it.",
        examples=["native"],
    )
    resource: str | None = Field(
        default=None,
        description="Optional identifier of what's being paid for, for logging.",
        examples=["https://api.example.com/v1/inference"],
    )
    spend_auth_entry_xdr: str = Field(
        description="The signed version of the entry returned by /relay/prepare.",
        examples=[_EXAMPLE_XDR],
    )
    transfer_auth_entry_xdr: str = Field(
        description="The signed version of the entry returned by /relay/prepare.",
        examples=[_EXAMPLE_XDR],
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

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "approved",
                    "transaction_id": "tx_01J9Z8K7M6N5P4Q3R2S1T0V9WX",
                    "destination": _EXAMPLE_DEST,
                    "amount": "1000000",
                    "token": "native",
                    "payment_tx_hash": _EXAMPLE_TX_HASH,
                    "contract_tx_hash": _EXAMPLE_TX_HASH,
                    "spent_today": 1000000.0,
                    "remaining_today": 9000000.0,
                }
            ]
        }
    )

    status: PaymentStatus = Field(description="Outcome of the relay attempt ('approved' or 'rejected').", examples=[PaymentStatus.APPROVED])
    transaction_id: str = Field(
        description="ID of the log row for this attempt (see /transactions/{id}).",
        examples=["tx_01J9Z8K7M6N5P4Q3R2S1T0V9WX"],
    )
    destination: str = Field(description="Destination Stellar address (G...) of the payment.", examples=[_EXAMPLE_DEST])
    amount: str = Field(description="Requested payment amount in the token's smallest unit.", examples=["1000000"])
    token: str = Field(description="Token identifier passed in the request.", examples=["native"])

    rejection: RejectionDetail | None = Field(default=None, description="Present only when status is 'rejected'.")
    payment_tx_hash: str | None = Field(
        default=None,
        description="Stellar tx hash of the submitted transfer, once confirmed.",
        examples=[_EXAMPLE_TX_HASH],
    )
    contract_tx_hash: str | None = Field(
        default=None,
        description="Tx hash of the on-chain check_and_record_spend call.",
        examples=[_EXAMPLE_TX_HASH],
    )
    spent_today: float | None = Field(
        default=None,
        description="Total spend for the current UTC day, per the contract, after this payment.",
        examples=[1000000.0],
    )
    remaining_today: float | None = Field(
        default=None,
        description="Remaining daily budget after this payment.",
        examples=[9000000.0],
    )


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
        default=60,
        ge=1,
        le=3600,
        description="`maxTimeoutSeconds` from the requirement; bounds the payment entry's lifetime.",
        examples=[60],
    )
    resource: str | None = Field(
        default=None,
        description="The URL being paid for, for the log.",
        examples=["https://paid.example.com/resource"],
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
    """Unsigned authorization entries and transaction returned by `POST /relay/x402/prepare`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "network_passphrase": _EXAMPLE_PASSPHRASE,
                    "spend_auth_entry_xdr": _EXAMPLE_XDR,
                    "spend_valid_until_ledger": 123456,
                    "payment_transaction_xdr": _EXAMPLE_XDR,
                    "payment_auth_entry_xdr": _EXAMPLE_XDR,
                    "payment_valid_until_ledger": 123456,
                }
            ]
        }
    )

    network_passphrase: str = Field(description="Network passphrase for the prepared entries.", examples=[_EXAMPLE_PASSPHRASE])
    spend_auth_entry_xdr: str = Field(
        description="Unsigned check_and_record_spend entry. Sign it and send it to /relay/x402/authorize.",
        examples=[_EXAMPLE_XDR],
    )
    spend_valid_until_ledger: int = Field(description="Ledger sequence number until which the spend auth entry is valid.", examples=[123456])
    payment_transaction_xdr: str = Field(
        description="Unsigned TransactionEnvelope for the x402 payload: one transfer(agent, pay_to, amount) on asset. Sign only its auth entry, and only after /relay/x402/authorize approves.",
        examples=[_EXAMPLE_XDR],
    )
    payment_auth_entry_xdr: str = Field(
        description="The unsigned auth entry inside payment_transaction_xdr.",
        examples=[_EXAMPLE_XDR],
    )
    payment_valid_until_ledger: int = Field(description="Ledger sequence number until which the payment auth entry is valid.", examples=[123456])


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
    """Result of authorizing and recording an x402 payment on-chain."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "approved",
                    "transaction_id": "tx_01J9Z8K7M6N5P4Q3R2S1T0V9WX",
                    "contract_tx_hash": _EXAMPLE_TX_HASH,
                    "spent_today": 1000000.0,
                    "remaining_today": 9000000.0,
                }
            ]
        }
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

    status: PaymentStatus = Field(description="Authorization result ('approved' or 'rejected').", examples=[PaymentStatus.APPROVED])
    transaction_id: str = Field(
        description="Log row for this attempt (see /transactions/{id}).",
        examples=["tx_01J9Z8K7M6N5P4Q3R2S1T0V9WX"],
    )
    contract_tx_hash: str | None = Field(
        default=None,
        description="Tx hash of the on-chain check_and_record_spend call that recorded this spend.",
        examples=[_EXAMPLE_TX_HASH],
    )
    spent_today: float | None = Field(default=None, description="Updated daily spend total in smallest units.", examples=[1000000.0])
    remaining_today: float | None = Field(default=None, description="Remaining daily budget in smallest units.", examples=[9000000.0])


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

    items: list = Field(description="Items in the current page.")
    total: int = Field(description="Total rows matching the filter, independent of page size.", examples=[1])
    limit: int = Field(description="Maximum number of items requested per page.", examples=[50])
    offset: int = Field(description="Zero-based offset into the filtered result set.", examples=[0])


class TransactionPage(Page):
    """Paginated list of transaction log records."""

    items: list[TransactionOut] = Field(description="Transactions in the current page, newest first.")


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

    period_start: datetime = Field(description="Start timestamp of the bucket (UTC).", examples=[_EXAMPLE_TS_START])
    approved_count: int = Field(description="Count of approved attempts in this bucket.", examples=[4])
    rejected_count: int = Field(description="Count of rejected attempts in this bucket.", examples=[1])
    approved_amount: float = Field(description="Total approved amount in smallest units.", examples=[4000000.0])


class AgentSpend(BaseModel):
    agent: str | None = Field(description="Agent Stellar address, or null for spends without an agent (e.g., from sync worker).")
    total_spent: float
    payment_count: int


class AgentSummaryResponse(BaseModel):
    by_agent: list[AgentSpend]


class StatsResponse(BaseModel):
    """Aggregate transaction statistics for the dashboard."""

    by_destination: list[DestinationSpend] = Field(description="Approved spend grouped by destination, descending.")
    over_time: list[StatsBucket] = Field(description="Approval/rejection counts bucketed chronologically.")


class AllowlistEntryOut(BaseModel):
    """An approved destination entry in the on-chain policy allowlist."""

    destination: str = Field(description="Approved destination address (G... or C...).", examples=[_EXAMPLE_DEST])
    category: str = Field(description="Category tag the owner gave this destination, e.g. 'compute'.", examples=["compute"])


class PolicyResponse(BaseModel):
    """Read-only serialization of the contract's get_policy() and get_spend_status()."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "owner": _EXAMPLE_OWNER,
                    "agents": [_EXAMPLE_AGENT],
                    "token": _EXAMPLE_TOKEN_CONTRACT,
                    "daily_cap": 10000000000,
                    "per_call_max": 3000000000,
                    "kill_switch_active": False,
                    "allowlist": [{"destination": _EXAMPLE_DEST, "category": "compute"}],
                    "spent_today": 500000000,
                    "remaining_today": 9500000000,
                    "period_start": _EXAMPLE_TS_START,
                    "fetched_at": _EXAMPLE_TS_FETCHED,
                }
            ]
        }
    )

    owner: str = Field(description="Address of the policy owner, the only key that can change policy.", examples=[_EXAMPLE_OWNER])
    agents: list[str] = Field(description="Registered agent addresses allowed to request spends.", examples=[[_EXAMPLE_AGENT]])
    token: str = Field(description="SEP-41 contract ID of the token this policy governs.", examples=[_EXAMPLE_TOKEN_CONTRACT])
    daily_cap: int = Field(description="Maximum total spend per UTC day, in the token's smallest unit.", examples=[10000000000])
    per_call_max: int = Field(description="Maximum amount of any single spend, in the token's smallest unit.", examples=[3000000000])
    kill_switch_active: bool = Field(
        description="True while all spending is halted. Read with ?fresh=true before relying on it.",
        examples=[False],
    )
    allowlist: list[AllowlistEntryOut] = Field(
        description="Every destination spends may go to.",
        examples=[[{"destination": _EXAMPLE_DEST, "category": "compute"}]],
    )
    spent_today: int = Field(description="Total approved spend in the current UTC day, per get_spend_status().", examples=[500000000])
    remaining_today: int = Field(
        description="daily_cap minus spent_today, per get_spend_status(). Can be negative if the cap was lowered below today's spend.",
        examples=[9500000000],
    )
    period_start: datetime = Field(description="Start (00:00 UTC) of the day spent_today covers.", examples=[_EXAMPLE_TS_START])
    fetched_at: datetime = Field(
        description="When this backend read these values from the chain (UTC). Older than now by at most the cache TTL unless ?fresh=true.",
        examples=[_EXAMPLE_TS_FETCHED],
    )


class PolicyUnavailableDetail(BaseModel):
    """Error detail returned when policy cannot be read from the chain."""

    error: Literal["policy_unavailable"] = Field(default="policy_unavailable", description="Machine-readable error code.")
    message: str = Field(description="Error description.", examples=["Timed out reading policy from the chain."])


class PolicyUnavailableResponse(BaseModel):
    """502 response body when `GET /policy` cannot read the Soroban contract."""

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
    """Unsigned Soroban transaction built for a wallet (e.g. Freighter) to sign and submit."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "xdr": _EXAMPLE_XDR,
                    "network_passphrase": _EXAMPLE_PASSPHRASE,
                    "description": "Set daily cap to 10000000000",
                }
            ]
        }
    )

    xdr: str = Field(description="Base64-encoded unsigned TransactionEnvelope XDR.", examples=[_EXAMPLE_XDR])
    network_passphrase: str = Field(description="Target network passphrase.", examples=[_EXAMPLE_PASSPHRASE])
    description: str = Field(description="Human-readable summary of what this transaction does.", examples=["Set daily cap to 10000000000"])


class OwnerActionRequest(BaseModel):
    """Base request payload for owner-authorized policy write endpoints."""

    owner_public_key: str = Field(
        description="Public key (G...) of the policy owner's wallet that will sign this transaction.",
        examples=[_EXAMPLE_OWNER],
    )


class SetDailyCapRequest(OwnerActionRequest):
    """Request to build an unsigned `update_daily_cap` transaction."""

    daily_cap: str = Field(description="New daily spend cap, as a decimal string in the token's smallest unit.", examples=["10000000000"])


class SetPerCallMaxRequest(OwnerActionRequest):
    """Request to build an unsigned `update_per_call_max` transaction."""

    per_call_max: str = Field(description="New per-call maximum, as a decimal string in the token's smallest unit.", examples=["3000000000"])


class AddAllowlistEntryRequest(OwnerActionRequest):
    """Request to build an unsigned `add_allowlist_entry` transaction."""

    destination: str = Field(description="Stellar address to approve.", examples=[_EXAMPLE_DEST])
    category: str = Field(
        pattern=r"^[A-Za-z0-9_]{1,32}$",
        description="Category tag, e.g. 'compute', 'data', 'api'. Stored on-chain as a Soroban Symbol: 1-32 chars of a-z, A-Z, 0-9, _.",
        examples=["compute"],
    )


class RemoveAllowlistEntryRequest(OwnerActionRequest):
    """Request to build an unsigned `remove_allowlist_entry` transaction."""

    destination: str = Field(description="Stellar address to revoke.", examples=[_EXAMPLE_DEST])


class AddAgentRequest(OwnerActionRequest):
    """Request to build an unsigned `add_agent` transaction."""

    agent: str = Field(description="Stellar address of the agent to register.", examples=[_EXAMPLE_AGENT])


class RemoveAgentRequest(OwnerActionRequest):
    """Request to build an unsigned `remove_agent` transaction."""

    agent: str = Field(
        description="Stellar address of the agent to deregister. Refused on-chain if it's the last remaining agent.",
        examples=[_EXAMPLE_AGENT],
    )


class KillSwitchRequest(OwnerActionRequest):
    """Request to build an unsigned `set_kill_switch` transaction."""

    active: bool = Field(description="True to halt all spending immediately; false to resume normal policy checks.", examples=[True])


class TransferOwnershipRequest(OwnerActionRequest):
    """Request to build step 1 (`transfer_ownership`) of a two-step ownership transfer."""

    new_owner: str = Field(
        description="Stellar address of the proposed new owner. Takes effect only once they call accept_ownership.",
        examples=[_EXAMPLE_AGENT],
    )


class AcceptOwnershipRequest(BaseModel):
    """Request to build step 2 (`accept_ownership`) of a two-step ownership transfer."""

    pending_owner_public_key: str = Field(
        description="Public key of the pending owner accepting the transfer — this wallet signs the returned transaction.",
        examples=[_EXAMPLE_AGENT],
    )


class ReadinessCheck(BaseModel):
    """Result of a single readiness probe dependency check."""

    model_config = {"extra": "allow"}  # checks add their own details, e.g. contract_id

    ok: bool = Field(description="Whether this dependency check passed.", examples=[True])
    error: str | None = Field(default=None, description="Why the check failed. Absent when ok.", examples=[None])


class ReadinessResponse(BaseModel):
    """Aggregated readiness response for `GET /ready`."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "ready",
                    "checks": {
                        "database": {"ok": True},
                        "rpc": {"ok": True, "network_passphrase": _EXAMPLE_PASSPHRASE},
                        "contract": {
                            "ok": True,
                            "contract_id": "CAICNEKYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVUK5",
                            "version_check": "unavailable",
                        },
                    },
                }
            ]
        }
    )

    status: Literal["ready", "not_ready"] = Field(description="Overall readiness state.", examples=["ready"])
    checks: dict[str, ReadinessCheck] = Field(description="One entry per dependency: database, rpc, contract.")


class VersionResponse(BaseModel):
    version: str = Field(description="Application version.")
    commit_sha: str | None = Field(
        default=None,
        description="Git commit SHA of the running build (from GIT_COMMIT_SHA), or null if unset.",
    )
    python_version: str = Field(description="Python runtime version.")
