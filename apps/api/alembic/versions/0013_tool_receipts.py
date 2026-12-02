"""tool receipts for idempotent side effects + demo target systems

Revision ID: 0013_tool_receipts
Revises: 0012_durable_execution
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0013_tool_receipts"
down_revision: str | None = "0012_durable_execution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tool_receipts",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(512), nullable=False),
        sa.Column("run_id", UUID, sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.String(255), nullable=False),
        sa.Column("invocation_id", sa.String(512), nullable=False),
        sa.Column("tool_name", sa.String(128), nullable=False),
        sa.Column("input_fingerprint", sa.String(64), nullable=False),
        sa.Column("input_json", JSONB, nullable=True),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("result_json", JSONB, nullable=True),
        sa.Column("external_receipt_id", sa.String(255), nullable=True),
        sa.Column("attempts_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("reconciliation_state", sa.String(32), nullable=False, server_default="not_required"),
        sa.Column("resolution", sa.String(32), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.String(255), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("idempotency_key", name="uq_tool_receipts_idempotency_key"),
    )
    op.create_index("ix_tool_receipts_run_id", "tool_receipts", ["run_id"])
    # Operator queue: receipts awaiting reconciliation.
    op.create_index(
        "ix_tool_receipts_reconciliation", "tool_receipts", ["reconciliation_state"],
        postgresql_where=sa.text("reconciliation_state = 'required'"),
    )

    op.create_table(
        "mock_tickets",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(512), nullable=False),
        sa.Column("run_id", UUID, nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        _ts("created_at"),
        sa.UniqueConstraint("idempotency_key", name="uq_mock_tickets_idempotency_key"),
    )
    op.create_table(
        "mock_notifications",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("run_id", UUID, nullable=True),
        sa.Column("recipient", sa.String(255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        _ts("created_at"),
    )
    op.create_index("ix_mock_notifications_run_id", "mock_notifications", ["run_id"])
    op.create_index("ix_mock_tickets_run_id", "mock_tickets", ["run_id"])


def downgrade() -> None:
    guard_downgrade("0013_tool_receipts")
    op.drop_table("mock_notifications")
    op.drop_table("mock_tickets")
    op.drop_index("ix_tool_receipts_reconciliation", table_name="tool_receipts")
    op.drop_index("ix_tool_receipts_run_id", table_name="tool_receipts")
    op.drop_table("tool_receipts")
