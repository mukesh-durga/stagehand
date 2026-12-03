"""Pydantic schema for trace events (API read path)."""

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_serializer


class TraceEventResponse(BaseModel):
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

    @field_serializer("timestamp")
    def _fixed_width_timestamp(self, value: datetime) -> str:
        """Always ``YYYY-MM-DDTHH:MM:SS.ffffffZ``.

        Pydantic drops the fraction when it is zero (``...:07Z``), so a client
        sorting the strings put that event after ``...:06.988000Z`` events.
        """
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
