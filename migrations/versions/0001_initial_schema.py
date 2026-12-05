"""Initial schema: exactly what v0.1 created with Base.metadata.create_all.

A v0.1 database already has these tables but no alembic_version table;
app/migrations.py stamps such a database at this revision instead of
running it (see README "Database migrations"). tests/test_migrations.py
checks both paths against tests/fixtures/v0_1_schema.sql.

Enum columns store member *names* (e.g. 'APPROVED'), as SQLAlchemy's Enum
does by default; that is what v0.1 wrote.

Revision ID: 0001
Revises:
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "contract_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("ledger", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("topic", sa.String(length=256), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("contract_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_contract_events_event_type"), ["event_type"], unique=False)
        batch_op.create_index(batch_op.f("ix_contract_events_ledger"), ["ledger"], unique=False)

    op.create_table(
        "sync_cursor",
        sa.Column("id", sa.String(length=16), nullable=False),
        sa.Column("last_ledger", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "transactions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("agent", sa.String(length=64), nullable=True),
        sa.Column("destination", sa.String(length=64), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("status", sa.Enum("APPROVED", "REJECTED", name="paymentstatus"), nullable=False),
        sa.Column(
            "rejection_reason",
            sa.Enum(
                "DESTINATION_NOT_ALLOWLISTED",
                "PER_CALL_MAX_EXCEEDED",
                "DAILY_CAP_EXCEEDED",
                "KILL_SWITCH_ACTIVE",
                "CHAIN_AUTHORIZATION_DENIED",
                "UPSTREAM_ERROR",
                name="rejectionreason",
            ),
            nullable=True,
        ),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("payment_tx_hash", sa.String(length=64), nullable=True),
        sa.Column("contract_tx_hash", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_transactions_agent"), ["agent"], unique=False)
        batch_op.create_index(batch_op.f("ix_transactions_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_transactions_destination"), ["destination"], unique=False)
        batch_op.create_index("ix_transactions_destination_created_at", ["destination", "created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_transactions_status"), ["status"], unique=False)
        batch_op.create_index("ix_transactions_status_created_at", ["status", "created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_transactions_token"), ["token"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_transactions_token"))
        batch_op.drop_index("ix_transactions_status_created_at")
        batch_op.drop_index(batch_op.f("ix_transactions_status"))
        batch_op.drop_index("ix_transactions_destination_created_at")
        batch_op.drop_index(batch_op.f("ix_transactions_destination"))
        batch_op.drop_index(batch_op.f("ix_transactions_created_at"))
        batch_op.drop_index(batch_op.f("ix_transactions_agent"))

    op.drop_table("transactions")
    op.drop_table("sync_cursor")
    with op.batch_alter_table("contract_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_contract_events_ledger"))
        batch_op.drop_index(batch_op.f("ix_contract_events_event_type"))

    op.drop_table("contract_events")
