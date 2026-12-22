"""Add index on (agent, status, created_at) for per-agent spend queries.

This index optimizes the new GET /transactions/summary/by-agent endpoint,
which groups by agent and sums amounts for APPROVED transactions.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.create_index("ix_transactions_agent_status_created_at", ["agent", "status", "created_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("transactions", schema=None) as batch_op:
        batch_op.drop_index("ix_transactions_agent_status_created_at")
