"""composite indexes for owner-scoped analytics (measured; see docs/performance.md)

Each index replaces a single-column index on its leading column, so write cost
does not grow:
  workflow_runs (workflow_id, created_at)                 replaces ix_workflow_runs_workflow_id
  trace_events_pg (workflow_id, event_type, timestamp)    replaces ix_trace_events_pg_workflow_id
  usage_events (workflow_id, event_type)                  replaces ix_usage_events_workflow_id
  (and drops ix_usage_events_event_type: 3 distinct values, misled the planner)

Revision ID: 0016_analytics_indexes
Revises: 0015_workflow_ownership
Create Date: 2026-12-01

"""
from collections.abc import Sequence

from alembic import op

revision: str = "0016_analytics_indexes"
down_revision: str | None = "0015_workflow_ownership"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_workflow_runs_workflow_created", "workflow_runs", ["workflow_id", "created_at"])
    op.drop_index("ix_workflow_runs_workflow_id", table_name="workflow_runs")
    op.create_index(
        "ix_trace_events_pg_wf_type_ts", "trace_events_pg", ["workflow_id", "event_type", "timestamp"]
    )
    op.drop_index("ix_trace_events_pg_workflow_id", table_name="trace_events_pg")
    op.create_index("ix_usage_events_wf_type", "usage_events", ["workflow_id", "event_type"])
    op.drop_index("ix_usage_events_workflow_id", table_name="usage_events")
    # event_type has 3 distinct values: the single-column index is near useless
    # and made the planner pick a slower plan for owner-scoped summaries.
    op.drop_index("ix_usage_events_event_type", table_name="usage_events")


def downgrade() -> None:
    op.create_index("ix_usage_events_event_type", "usage_events", ["event_type"])
    op.create_index("ix_usage_events_workflow_id", "usage_events", ["workflow_id"])
    op.drop_index("ix_usage_events_wf_type", table_name="usage_events")
    op.create_index("ix_trace_events_pg_workflow_id", "trace_events_pg", ["workflow_id"])
    op.drop_index("ix_trace_events_pg_wf_type_ts", table_name="trace_events_pg")
    op.create_index("ix_workflow_runs_workflow_id", "workflow_runs", ["workflow_id"])
    op.drop_index("ix_workflow_runs_workflow_created", table_name="workflow_runs")
