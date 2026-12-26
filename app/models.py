"""
SQLAlchemy ORM models for Bridle Backend's local log/cache database.

This database is a *read-optimized mirror* of chain activity, not a source
of truth — the Soroban contract remains authoritative for policy and spend
state. Rows here exist so the dashboard has something fast and query-able
to read.
"""

import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import DateTime, Enum, Float, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

AGENT_LABEL_MAX_LENGTH = 64


class StroopAmount(TypeDecorator):
    """Exact integer token amount (stroops/smallest unit).

    Stored as Numeric(38, 0) so values above 2^53 keep full precision on all
    backends. Binds/returns as Python int (never float) to avoid JS/SQLite
    float rounding.
    """

    impl = Numeric(38, 0)
    cache_ok = True

    def bind_processor(self, dialect):
        # Bypass Numeric's default processor which can route through float and
        # lose precision for integers > 2^53 (notably on SQLite).
        def process(value):
            if value is None:
                return None
            if isinstance(value, float):
                raise TypeError("amount must be an integer, not float")
            return int(value)

        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None:
                return None
            # value may be int (sqlite) or Decimal (postgres numeric).
            if isinstance(value, float):
                # Should not happen given bind_processor, but avoid silent loss.
                return int(Decimal(str(value)))
            return int(value)

        return process


def _uuid() -> str:
    return uuid.uuid4().hex


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PaymentStatus(str, enum.Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


class RejectionReason(str, enum.Enum):
    """Structured rejection reasons surfaced to callers and the SDK.

    Adding a new category: append a member here, handle it in
    app/services/policy_service.py, and document it in the README's
    endpoint table. Nothing else needs to change.
    """

    DESTINATION_NOT_ALLOWLISTED = "destination_not_allowlisted"
    PER_CALL_MAX_EXCEEDED = "per_call_max_exceeded"
    DAILY_CAP_EXCEEDED = "daily_cap_exceeded"
    KILL_SWITCH_ACTIVE = "kill_switch_active"
    CHAIN_AUTHORIZATION_DENIED = "chain_authorization_denied"
    UPSTREAM_ERROR = "upstream_error"


class Transaction(Base):
    """One attempted payment, whether it was approved or rejected.

    Rows are written from two places: the /relay endpoint (the normal path)
    and the sync worker (backfilling spends that happened on-chain without
    going through this backend, e.g. manual contract calls during testing).
    `source` distinguishes the two so the log stays honest about provenance.

    The /relay endpoint uses idempotency keys to prevent duplicate records
    when the same payment request arrives concurrently.
    """

    __tablename__ = "transactions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)

    # Contract supports multiple registered agents; this is which one
    # requested the payment (its Stellar address). Null for rows backfilled
    # by the sync worker from an event that doesn't carry it cleanly.
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    destination: Mapped[str] = mapped_column(String(64), index=True)
    token: Mapped[str] = mapped_column(String(64), index=True)
    amount: Mapped[int] = mapped_column(StroopAmount)

    status: Mapped[PaymentStatus] = mapped_column(Enum(PaymentStatus), index=True)
    rejection_reason: Mapped[str | None] = mapped_column(Enum(RejectionReason), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Populated once the destination payment itself has been submitted
    # (approved requests only; null for rejections or if submission is
    # still pending/failed after chain authorization succeeded).
    payment_tx_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Hash of the on-chain check_and_record_spend invocation, when one was made.
    contract_tx_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Idempotency key provided by the client to prevent duplicate records
    # for the same payment attempt. Unique constraint prevents concurrent
    # identical requests from creating multiple rows.
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True, unique=True)

    source: Mapped[str] = mapped_column(String(16), default="relay")  # "relay" | "sync"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)

    __table_args__ = (
        Index("ix_transactions_status_created_at", "status", "created_at"),
        Index("ix_transactions_destination_created_at", "destination", "created_at"),
        UniqueConstraint("contract_tx_hash", name="uq_transactions_contract_tx_hash"),
    )


class AgentLabel(Base):
    """Optional server-side display label for a registered agent address."""

    __tablename__ = "agent_labels"

    agent: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(AGENT_LABEL_MAX_LENGTH))


class ContractEvent(Base):
    """Raw contract events pulled by the sync worker, kept for audit/debugging.

    Distinct from Transaction: this is the unprocessed event feed (spend
    approved/rejected, policy changed, kill switch toggled); Transaction
    rows are the derived, dashboard-friendly view built from spend events.
    """

    __tablename__ = "contract_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    tx_hash: Mapped[str] = mapped_column(String(64))
    ledger: Mapped[int] = mapped_column(index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    topic: Mapped[str] = mapped_column(String(256))
    data: Mapped[str] = mapped_column(Text)  # JSON-encoded event payload
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    __table_args__ = (UniqueConstraint("tx_hash", "ledger", "event_type", "topic", name="uq_contract_events_source"),)


class WebhookDelivery(Base):
    """Durable audit record for an outbound contract-event webhook delivery."""

    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    event_id: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    webhook_url: Mapped[str] = mapped_column(String(2048))
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    response_status: Mapped[int | None] = mapped_column(nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("event_id", "webhook_url", name="uq_webhook_deliveries_event_url"),)


class SyncCursor(Base):
    """Single-row bookmark of the last ledger the sync worker has processed.

    Single-contract, single-cursor by design (see repo's v1 scope note);
    a future multi-contract deployment would key this by contract_id.
    """

    __tablename__ = "sync_cursor"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=lambda: "default")
    last_ledger: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class IdempotencyRecord(Base):
    """Stored response for a relay request keyed by client-supplied Idempotency-Key.

    Scoped by (key, endpoint) so a client can reuse the same key across
    /relay/prepare and /relay/submit without colliding, while repeating the
    same endpoint with a different body is rejected with 409 Conflict.
    """

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
