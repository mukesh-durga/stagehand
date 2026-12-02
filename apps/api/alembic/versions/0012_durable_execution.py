"""durable execution: run leases, fencing tokens, outbox marker, node checkpoints

Revision ID: 0012_durable_execution
Revises: 0011_run_budget
Create Date: 2026-12-01

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.db.migration_guard import guard_downgrade

revision: str = "0012_durable_execution"
down_revision: str | None = "0011_run_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workflow_runs", sa.Column("lease_owner", sa.String(128), nullable=True))
    op.add_column(
        "workflow_runs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "workflow_runs",
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "workflow_runs",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "workflow_runs",
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Outbox marker: NULL means the run row exists but its queue message may not.
    # Existing rows are marked dispatched so the sweeper never re-enqueues history.
    op.add_column(
        "workflow_runs",
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE workflow_runs SET dispatched_at = created_at")
    # Sweeper access paths: undispatched queued runs, orphaned running runs.
    op.create_index(
        "ix_workflow_runs_status_dispatched", "workflow_runs", ["status", "dispatched_at"]
    )
    op.create_index(
        "ix_workflow_runs_status_lease", "workflow_runs", ["status", "lease_expires_at"]
    )

    op.create_table(
        "node_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workflow_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("node_id", sa.String(255), nullable=False),
        sa.Column("node_type", sa.String(32), nullable=False),
        sa.Column("invocation_id", sa.String(512), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "attempts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "depends_on",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("input_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "checkpoint_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("worker_id", sa.String(128), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.UniqueConstraint("run_id", "node_id", name="uq_node_executions_run_node"),
    )


def downgrade() -> None:
    guard_downgrade("0012_durable_execution")
    op.drop_table("node_executions")
    op.drop_index("ix_workflow_runs_status_lease", table_name="workflow_runs")
    op.drop_index("ix_workflow_runs_status_dispatched", table_name="workflow_runs")
    for col in (
        "dispatched_at",
        "last_heartbeat_at",
        "attempt_count",
        "fencing_token",
        "lease_expires_at",
        "lease_owner",
    ):
        op.drop_column("workflow_runs", col)
