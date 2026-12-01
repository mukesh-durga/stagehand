"""TraceEvent schema and trace Redis key helpers."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# Event types supported so far.
EVENT_TYPES = {
    "run_started",
    "node_started",
    "node_completed",
    "node_failed",
    "run_completed",
    "run_failed",
    # Enhancement II (audit A-TR-1): cancellation is its own terminal event,
    # not a run_failed whose message happens to start with "cancelled".
    "run_cancelled",
    # Milestone 9: model and tool calls.
    "model_called",
    "model_completed",
    "tool_called",
    "tool_completed",
    "tool_failed",
    # Milestone 10: retry and fallback.
    "retry_scheduled",
    "fallback_used",
    # Milestone 15: adaptive routing.
    "routing_decision",
    # Runtime upgrade phase 1: budget governance.
    "budget_warning",
    "budget_exceeded",
    # Runtime upgrade phase 2: durable execution.
    "run_recovered",
    "checkpoint_reused",
    # Runtime upgrade phase 3: idempotent tools.
    "tool_receipt_reused",
    "tool_reconciliation_required",
    "run_needs_reconciliation",
    # Runtime upgrade phase 8: conditional control flow.
    "branch_selected",
    "node_skipped",
    # Enhancement II phase 16: dynamic agent loops.
    "agent_step",
    "agent_resumed",
    "tool_request_rejected",
}


class TraceEvent(BaseModel):
    event_id: str
    run_id: str
    workflow_id: str
    workflow_version_id: str
    node_id: str = ""
    event_type: str
    status: str
    timestamp: datetime
    latency_ms: int = 0
    model_name: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    tool_name: str = ""
    retry_count: int = 0
    error_message: str = ""
    metadata_json: dict[str, Any] = Field(default_factory=dict)


def run_events_key(run_id: str) -> str:
    """Redis key (a list) where a run's trace events are published.

    A simple Redis list via RPUSH — separate from the job queue
    (`queue:workflow_runs`). Milestone 8 will consume this for live streaming.
    """
    return f"run:{run_id}:events"
