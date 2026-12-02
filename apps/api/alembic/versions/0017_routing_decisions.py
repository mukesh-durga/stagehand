"""routing_decisions: one row per adaptive routing decision (Phase 18)

The worker writes a row when it chooses a model for a step (before the call)
and records the step's outcome. A reward becomes available either immediately
(the call failed: reward 0) or when the run is evaluated (quality arrives).
Routing statistics are computed from these rows per (route_key, policy):
- the row is an idempotent log, so concurrent evals cannot double-count;
- sliding-window and discounted policies can see the order of observations;
- the model that actually answered (fallback) is recorded separately.

model_routing_stats is no longer written (kept for its historical rows).

Revision ID: 0017_routing_decisions
Revises: 0016_analytics_indexes
Create Date: 2026-12-02

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db.migration_guard import guard_downgrade
from sqlalchemy.dialects import postgresql

revision: str = "0017_routing_decisions"
down_revision: str | None = "0016_analytics_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "routing_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("node_id", sa.String(255), nullable=False),
        sa.Column("workflow_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("workflow_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("route_key", sa.String(512), nullable=False),
        sa.Column("policy", sa.String(32), nullable=False),
        sa.Column("policy_params", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("candidates", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("selected_model", sa.String(255), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False, server_default=""),
        sa.Column("scores", postgresql.JSONB(), nullable=False, server_default="{}"),
        # pending | completed | failed | unavailable | aborted
        sa.Column("outcome", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("answered_by", sa.String(255), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("quality", sa.Float(), nullable=True),
        sa.Column("reward", sa.Float(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", "node_id", name="uq_routing_decision_run_node"),
    )
    op.create_index("ix_routing_decisions_route_policy_observed", "routing_decisions",
                    ["route_key", "policy", "observed_at"])
    op.create_index("ix_routing_decisions_route_policy_decided", "routing_decisions",
                    ["route_key", "policy", "decided_at"])
    op.create_index("ix_routing_decisions_workflow_id", "routing_decisions", ["workflow_id"])
    # model availability is looked up across routes: recent outcomes per model
    op.create_index("ix_routing_decisions_model_finished", "routing_decisions",
                    ["selected_model", "finished_at"])


def downgrade() -> None:
    guard_downgrade("0017_routing_decisions")
    op.drop_index("ix_routing_decisions_model_finished", table_name="routing_decisions")
    op.drop_index("ix_routing_decisions_workflow_id", table_name="routing_decisions")
    op.drop_index("ix_routing_decisions_route_policy_decided", table_name="routing_decisions")
    op.drop_index("ix_routing_decisions_route_policy_observed", table_name="routing_decisions")
    op.drop_table("routing_decisions")
