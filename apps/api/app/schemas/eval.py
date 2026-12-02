"""Pydantic schemas for the eval harness."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

EVAL_TYPES = (
    "exact_match",
    "normalized_match",
    "classification",
    "field_accuracy",
    "json_schema",
    "tool_usage",
    "tool_sequence",
    "keyword_coverage",
    "grounding",
    "latency",
    "cost",
    "llm_as_judge",
)

# Evaluators that measure answer quality (feed the routing reward). Latency and
# cost are resource measures and are never averaged into quality.
QUALITY_EVAL_TYPES = (
    "exact_match",
    "normalized_match",
    "classification",
    "field_accuracy",
    "json_schema",
    "tool_usage",
    "tool_sequence",
    "keyword_coverage",
    "grounding",
    "llm_as_judge",
)

# Base defaults; reference-based quality evals are added when references are given.
DEFAULT_EVAL_TYPES = ["latency", "cost"]


class EvalRequest(BaseModel):
    eval_types: list[str] | None = None
    expected_output: Any | None = None
    expected_schema: dict[str, Any] | None = None
    expected_tools: list[str] | None = None
    max_latency_ms: int | None = None
    max_cost_usd: float | None = None
    judge_prompt: str | None = None
    # classification: the expected label and (optionally) the allowed label set.
    expected_label: str | None = None
    labels: list[str] | None = None
    # field_accuracy: expected key -> value (numbers compared with tolerance).
    expected_fields: dict[str, Any] | None = None
    # keyword_coverage / grounding (Phase 19): facts the answer must state,
    # an optional word limit, and the source context the answer must stay within.
    expected_keywords: list[str] | None = Field(default=None, max_length=50)
    max_words: int | None = Field(default=None, ge=1, le=10_000)
    context: str | None = Field(default=None, max_length=50_000)


class EvalResultResponse(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    workflow_id: uuid.UUID
    workflow_version_id: uuid.UUID
    eval_type: str
    success_score: float
    tool_correctness_score: float | None
    format_score: float | None
    quality_score: float | None
    cost_score: float | None
    latency_score: float | None
    passed: bool
    feedback: str | None
    metadata_json: dict[str, Any]
    created_at: datetime
