"""Pydantic schemas for workflow runs."""

import json
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator


class RunConfig(BaseModel):
    """Optional per-run limits. Unset fields fall back to settings defaults.

    Bounds keep a single run from requesting unbounded resources.
    """

    max_steps: int | None = Field(default=None, ge=1, le=1000)
    max_cost_usd: float | None = Field(default=None, ge=0, le=100)
    max_runtime_seconds: int | None = Field(default=None, ge=1, le=3600)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    # Parallel branches executed at once for this run.
    max_concurrency: int | None = Field(default=None, ge=1, le=16)


class RunBudget(BaseModel):
    """Budget limits and consumption (consumed includes conservative estimates)."""

    limit_usd: float | None
    consumed_usd: float
    remaining_usd: float | None
    limit_tokens: int | None
    consumed_tokens: int
    remaining_tokens: int | None
    reserved_usd: float = 0.0
    overrun_usd: float = 0.0
    utilization: float | None
    cost_sources: list[str] = Field(default_factory=list)


MAX_RUN_INPUT_BYTES = 64_000


class WorkflowRunCreate(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    run_config: RunConfig | None = None

    @field_validator("input")
    @classmethod
    def _bounded_input(cls, v: dict[str, Any]) -> dict[str, Any]:
        # Run input is persisted, sent to models and copied into checkpoints.
        if len(json.dumps(v, default=str)) > MAX_RUN_INPUT_BYTES:
            raise ValueError(f"run input exceeds {MAX_RUN_INPUT_BYTES} bytes")
        return v


class WorkflowRunResponse(BaseModel):
    id: uuid.UUID
    workflow_id: uuid.UUID
    workflow_version_id: uuid.UUID
    status: str
    replay_of_run_id: uuid.UUID | None
    input: dict[str, Any]
    output: dict[str, Any] | None
    error_message: str | None
    total_latency_ms: int | None
    total_input_tokens: int | None
    total_output_tokens: int | None
    estimated_cost_usd: float | None
    termination_reason: str | None = None
    run_config: dict[str, Any] | None = None
    budget: RunBudget | None = None
    # Durable execution: attempts > 1 means the run was recovered by another worker.
    attempt_count: int = 0
    recovered: bool = False
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    dispatched_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NodeExecutionResponse(BaseModel):
    """A durable step checkpoint."""

    node_id: str
    node_type: str
    invocation_id: str
    status: str
    attempt_count: int
    attempts: list[dict[str, Any]]
    depends_on: list[str]
    input: Any | None
    output: Any | None
    error_message: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int | None
    worker_id: str | None
    fencing_token: int
    started_at: datetime | None
    completed_at: datetime | None
