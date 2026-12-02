"""Schemas for the tool catalog and tool receipts / reconciliation."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolCatalogEntry(BaseModel):
    name: str
    description: str
    side_effect: bool
    idempotency: str
    reconciliation: str
    timeout_ms: int
    max_retries: int
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    # Connector tools (Phase 25): which configured connection and contract.
    connection: str | None = None
    connector: str | None = None
    contract: str | None = None


class ToolReceiptResponse(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    node_id: str
    tool_name: str
    idempotency_key: str
    input_fingerprint: str
    input: Any | None
    state: str
    result: Any | None
    external_receipt_id: str | None
    attempts: list[dict[str, Any]]
    error_message: str | None
    reconciliation_state: str
    resolution: str | None
    resolution_note: str | None
    resolved_by: str | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ResolveReceiptRequest(BaseModel):
    """Operator decision after checking the target system."""

    outcome: Literal["succeeded", "failed"]
    # For "succeeded": the effect's result as observed in the target system.
    result: dict[str, Any] | None = None
    note: str | None = Field(default=None, max_length=2000)
