"""Refuse migration downgrades that would silently delete data (Phase 28).

Every downgrade except 0016 drops tables or columns. Before Phase 28, running
``alembic downgrade`` on a database with data simply deleted that data. Now
each such downgrade first calls :func:`guard_downgrade`. It checks whether any
table or column it is about to drop holds data, and refuses unless the
operator sets ``STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE=1``.

Empty tables are dropped without asking, so rolling back a fresh or test
database still works. Alembic runs the downgrade in one transaction, so a
refusal leaves the schema and the data as they were.

``DESTRUCTIVE_DOWNGRADES`` is also the reference behind the table in
docs/release/MIGRATION.md ("What each downgrade deletes").
"""

from __future__ import annotations

import os

from sqlalchemy import text

ALLOW_ENV = "STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE"

# revision -> what its downgrade drops: (table, column) where column None = whole table.
DESTRUCTIVE_DOWNGRADES: dict[str, list[tuple[str, str | None]]] = {
    "0002_workflows": [("workflow_versions", None), ("workflows", None)],
    "0003_workflow_runs": [("workflow_runs", None)],
    "0004_run_replay": [("workflow_runs", "replay_of_run_id")],
    "0005_eval_results": [("eval_results", None)],
    "0006_routing_stats": [("model_routing_stats", None)],
    "0007_templates": [("templates", None)],
    "0008_usage_events": [("billing_customers", None), ("usage_events", None)],
    "0009_trace_events_pg": [("trace_events_pg", None)],
    "0010_users": [("users", None)],
    "0011_run_budget": [("workflow_runs", "termination_reason"), ("workflow_runs", "budget_json"),
                        ("workflow_runs", "run_config_json")],
    "0012_durable_execution": [("node_executions", None), ("workflow_runs", "lease_owner"),
                               ("workflow_runs", "dispatched_at"), ("workflow_runs", "fencing_token")],
    "0013_tool_receipts": [("tool_receipts", None), ("mock_tickets", None), ("mock_notifications", None)],
    "0014_run_cancellation": [("workflow_runs", "cancel_requested_at")],
    "0015_workflow_ownership": [("workflows", "owner_id")],
    "0017_routing_decisions": [("routing_decisions", None)],
    "0018_auth_sessions": [("auth_sessions", None), ("refresh_tokens", None), ("users", "role")],
    "0019_webhooks": [("webhook_endpoints", None), ("webhook_deliveries", None)],
    "0020_artifacts": [("artifact_chunks", None), ("artifact_derived", None), ("artifacts", None)],
    "0021_chunk_locators": [("artifact_chunks", "source"), ("artifact_chunks", "locator")],
    "0022_provider_credentials": [("provider_credentials", None)],
    "0023_quotas": [("quota_reservations", None), ("quota_usage", None)],
    "0024_trace_event_spill": [("trace_event_spill", None)],
}


def _holds_data(bind, table: str, column: str | None) -> bool:  # type: ignore[no-untyped-def]
    exists = bind.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}).scalar()
    if not exists:
        return False
    where = ""
    if column is not None:
        has_col = bind.execute(text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name = :t AND column_name = :c"), {"t": table, "c": column}).scalar()
        if not has_col:
            return False
        where = f' WHERE "{column}" IS NOT NULL'
    return bool(bind.execute(text(f'SELECT EXISTS (SELECT 1 FROM "{table}"{where})')).scalar())


def data_at_risk(bind, revision: str) -> list[str]:  # type: ignore[no-untyped-def]
    return [f"{t}.{c}" if c else t for t, c in DESTRUCTIVE_DOWNGRADES.get(revision, [])
            if _holds_data(bind, t, c)]


def guard_downgrade(revision: str) -> None:
    """Call first in a destructive ``downgrade()``."""
    from alembic import op

    at_risk = data_at_risk(op.get_bind(), revision)
    if at_risk and os.environ.get(ALLOW_ENV) != "1":
        raise RuntimeError(
            f"downgrade of {revision} would delete data in: {', '.join(at_risk)}. "
            f"Back up the database first, then set {ALLOW_ENV}=1 to proceed "
            "(see docs/release/MIGRATION.md)."
        )
