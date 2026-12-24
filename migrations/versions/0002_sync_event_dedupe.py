"""Add database uniqueness for synced events and transactions.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("contract_events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tx_hash", sa.String(length=64), nullable=True))

    op.execute(sa.text("UPDATE contract_events SET tx_hash = 'legacy-' || id WHERE tx_hash IS NULL"))

    with op.batch_alter_table("contract_events", schema=None) as batch_op:
        batch_op.alter_column("tx_hash", existing_type=sa.String(length=64), nullable=False)
        batch_op.create_unique_constraint(
            "uq_contract_events_source",
            ["tx_hash", "ledger", "event_type", "topic"],
        )

    op.execute(
        sa.text(
            "DELETE FROM transactions "
            "WHERE contract_tx_hash IS NOT NULL "
            "AND id NOT IN ("
            "SELECT MIN(id) FROM transactions "
            "WHERE contract_tx_hash IS NOT NULL "
            "GROUP BY contract_tx_hash)"
        )
    )

    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.create_unique_constraint("uq_transactions_contract_tx_hash", ["contract_tx_hash"])


def downgrade() -> None:
    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.drop_constraint("uq_transactions_contract_tx_hash", type_="unique")

    with op.batch_alter_table("contract_events", schema=None) as batch_op:
        batch_op.drop_constraint("uq_contract_events_source", type_="unique")
        batch_op.drop_column("tx_hash")
