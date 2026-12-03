"""trace_event_spill: durable holding table for trace events ClickHouse refused (Phase 59)

When the worker's ClickHouse insert fails (for example while ClickHouse is
restarting), the batch is written here instead of being dropped. The API merges
these rows into a run's history (de-duplicated by ``event_id``), and the worker
drains them back into ClickHouse once it accepts writes again.

Same columns as ``trace_events_pg`` plus ``spilled_at``. Kept separate from
``trace_events_pg`` (the Postgres trace store) so draining never touches it.

Additive only.

Revision ID: 0024_trace_event_spill
Revises: 0023_quotas
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0024_trace_event_spill"
down_revision: str | None = "0023_quotas"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trace_event_spill",
        sa.Column("event_id", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workflow_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workflow_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("model_name", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("tool_name", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("metadata_json", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("spilled_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_trace_event_spill_run_id", "trace_event_spill", ["run_id"])
    op.create_index("ix_trace_event_spill_spilled_at", "trace_event_spill", ["spilled_at"])


def downgrade() -> None:
    guard_downgrade("0024_trace_event_spill")
    op.drop_index("ix_trace_event_spill_spilled_at", table_name="trace_event_spill")
    op.drop_index("ix_trace_event_spill_run_id", table_name="trace_event_spill")
    op.drop_table("trace_event_spill")
