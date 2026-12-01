"""Pydantic schemas for workflow runs."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class RunConfig(BaseModel):
    """Optional per-run limits. Unset fields fall back to settings defaults.

    Bounds keep a single run from requesting unbounded resources.
    """

    max_steps: int | None = Field(default=None, ge=1, le=1000)
    max_cost_usd: float | None = Field(default=None, ge=0, le=100)
    max_runtime_seconds: int | None = Field(default=None, ge=1, le=3600)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)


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


class WorkflowRunCreate(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    run_config: RunConfig | None = None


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
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
