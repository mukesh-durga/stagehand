"""Eval harness: score a completed/failed run with multiple evaluators.

Reference-based evaluators (exact/normalized match, classification, field
accuracy, JSON schema, tool usage) are deterministic. ``llm_as_judge`` calls a
local Ollama model when JUDGE_MODEL is configured and is refused otherwise; it
never returns a fabricated score.
"""

import json
import re
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models.eval import EvalResult
from app.db.models.run import WorkflowRun
from app.db.repositories.run_repository import RunRepository
from app.db.trace_store import TraceStore
from app.schemas.eval import (
    DEFAULT_EVAL_TYPES,
    EVAL_TYPES,
    QUALITY_EVAL_TYPES,
    EvalRequest,
    EvalResultResponse,
)
from app.services import judge, routing_service
from app.services.diff_service import _rows_to_dicts
from app.services.exceptions import (
    RunNotEvaluatableError,
    RunNotFoundError,
    UnknownEvalTypeError,
)

DEFAULT_MAX_LATENCY_MS = 5000
DEFAULT_MAX_COST_USD = 0.05


def _to_response(row: EvalResult) -> EvalResultResponse:
    return EvalResultResponse(
        id=row.id,
        run_id=row.run_id,
        workflow_id=row.workflow_id,
        workflow_version_id=row.workflow_version_id,
        eval_type=row.eval_type,
        success_score=row.success_score,
        tool_correctness_score=row.tool_correctness_score,
        format_score=row.format_score,
        quality_score=row.quality_score,
        cost_score=row.cost_score,
        latency_score=row.latency_score,
        passed=row.passed,
        feedback=row.feedback,
        metadata_json=row.metadata_json or {},
        created_at=row.created_at,
    )


# --- evaluators: each returns the EvalResult fields to persist ---


def _exact_match(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    actual = json.dumps(run.output_json if run.output_json is not None else {}, sort_keys=True)
    expected = json.dumps(
        req.expected_output if req.expected_output is not None else {}, sort_keys=True
    )
    score = 1.0 if actual == expected else 0.0
    return {
        "success_score": score,
        "format_score": score,
        "passed": score == 1.0,
        "feedback": "Output matches expected." if score else "Output differs from expected.",
        "metadata_json": {"expected": req.expected_output, "actual": run.output_json},
    }


def _json_schema(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    import jsonschema

    schema = req.expected_schema or {}
    actual = run.output_json or {}
    try:
        jsonschema.validate(actual, schema)
        score, feedback = 1.0, "Output matches schema."
    except jsonschema.ValidationError as exc:
        score, feedback = 0.0, f"Schema validation failed: {exc.message}"
    except Exception as exc:  # noqa: BLE001 - invalid schema etc.
        score, feedback = 0.0, f"Schema error: {exc}"
    return {
        "success_score": score,
        "format_score": score,
        "passed": score == 1.0,
        "feedback": feedback,
        "metadata_json": {"schema": schema},
    }


def _tool_usage(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    expected = req.expected_tools or []
    used = {
        e.get("tool_name")
        for e in events
        if e.get("event_type") in ("tool_called", "tool_completed") and e.get("tool_name")
    }
    if not expected:
        score, feedback = 1.0, "No tools required."
    else:
        matched = [t for t in expected if t in used]
        score = len(matched) / len(expected)
        feedback = f"Used {sorted(used)}; expected {expected}."
    return {
        "success_score": score,
        "tool_correctness_score": score,
        "passed": score == 1.0,
        "feedback": feedback,
        "metadata_json": {"expected_tools": expected, "tools_used": sorted(used)},
    }


def _latency(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    limit = req.max_latency_ms if req.max_latency_ms is not None else DEFAULT_MAX_LATENCY_MS
    actual = int(run.total_latency_ms or 0)
    if actual <= limit:
        score = 1.0
    elif actual > 0:
        score = round(limit / actual, 4)
    else:
        score = 1.0
    return {
        "success_score": score,
        "latency_score": score,
        "passed": actual <= limit,
        "feedback": f"{actual} ms vs limit {limit} ms",
        "metadata_json": {"actual_ms": actual, "limit_ms": limit},
    }


def _cost(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    limit = req.max_cost_usd if req.max_cost_usd is not None else DEFAULT_MAX_COST_USD
    actual = float(run.estimated_cost_usd or 0.0)
    if actual <= limit:
        score = 1.0
    elif actual > 0:
        score = round(limit / actual, 4)
    else:
        score = 1.0
    return {
        "success_score": score,
        "cost_score": score,
        "passed": actual <= limit,
        "feedback": f"${actual} vs limit ${limit}",
        "metadata_json": {"actual_usd": actual, "limit_usd": limit},
    }


def _output_text(run: WorkflowRun) -> str:
    """The run's final answer as text (agent text, tool result, or JSON)."""
    out = run.output_json
    if isinstance(out, dict):
        if isinstance(out.get("text"), str):
            return out["text"]
        if "result" in out:
            r = out["result"]
            return r if isinstance(r, str) else json.dumps(r, sort_keys=True)
    return json.dumps(out if out is not None else {}, sort_keys=True)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())).strip()


def _normalized_match(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    expected = req.expected_output if isinstance(req.expected_output, str) else json.dumps(
        req.expected_output, sort_keys=True
    )
    actual = _output_text(run)
    score = 1.0 if _norm(actual) == _norm(expected) else 0.0
    return {
        "success_score": score,
        "quality_score": score,
        "passed": score == 1.0,
        "feedback": "Normalized output matches." if score else "Normalized output differs.",
        "metadata_json": {"expected": expected, "actual": actual[:500]},
    }


def _classification(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    # Labels and output share one normalization (underscores become spaces on
    # both sides, so labels like "mock_create_ticket" still match).
    expected = _norm(req.expected_label or str(req.expected_output or ""))
    labels = [_norm(x) for x in (req.labels or [expected])]
    text = _norm(_output_text(run))
    predicted = next(
        (lab for lab in sorted(labels, key=len, reverse=True) if re.search(rf"\b{re.escape(lab)}\b", text)),
        None,
    )
    score = 1.0 if predicted == expected else 0.0
    return {
        "success_score": score,
        "quality_score": score,
        "format_score": 1.0 if text in labels else 0.0,
        "passed": score == 1.0,
        "feedback": f"predicted {predicted!r}, expected {expected!r}",
        "metadata_json": {"predicted": predicted, "expected": expected, "labels": labels},
    }


def _num(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except ValueError:
        return None


def _field_accuracy(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    expected = req.expected_fields or (req.expected_output if isinstance(req.expected_output, dict) else {})
    actual: Any = run.output_json
    if isinstance(actual, dict) and isinstance(actual.get("json"), dict):
        actual = actual["json"]  # structured agent output
    elif isinstance(actual, dict) and isinstance(actual.get("text"), str):
        try:
            actual = json.loads(actual["text"])
        except ValueError:
            actual = {}
    hits = {}
    for key, want in expected.items():
        got = actual.get(key) if isinstance(actual, dict) else None
        if _num(want) is not None and _num(got) is not None:
            hits[key] = abs(_num(got) - _num(want)) <= max(0.01, abs(_num(want)) * 1e-4)
        else:
            hits[key] = _norm(str(got)) == _norm(str(want))
    score = round(sum(hits.values()) / len(hits), 4) if hits else 0.0
    return {
        "success_score": score,
        "quality_score": score,
        "format_score": 1.0 if isinstance(actual, dict) and actual else 0.0,
        "passed": score == 1.0,
        "feedback": f"{sum(hits.values())}/{len(hits)} fields correct",
        "metadata_json": {"fields": hits},
    }


def _llm_as_judge(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    task = json.dumps(run.input_json or {}, sort_keys=True)
    j = judge.judge(task, _output_text(run), req.judge_prompt)
    return {
        "success_score": j.quality,
        "quality_score": j.quality,
        "passed": j.quality >= 0.75,
        "feedback": j.reason,
        "metadata_json": {
            "judge": "ollama",
            "model": j.model,
            "scores": j.scores,
            "spread": j.spread,
            "rubric": "1-5 correctness/completeness, normalized (s-1)/4",
            "criteria": (req.judge_prompt or "")[:200],
        },
    }


EVALUATORS: dict[str, Callable[[WorkflowRun, list[dict], EvalRequest], dict[str, Any]]] = {
    "exact_match": _exact_match,
    "normalized_match": _normalized_match,
    "classification": _classification,
    "field_accuracy": _field_accuracy,
    "json_schema": _json_schema,
    "tool_usage": _tool_usage,
    "latency": _latency,
    "cost": _cost,
    "llm_as_judge": _llm_as_judge,
}


def _default_types(req: EvalRequest) -> list[str]:
    types = list(DEFAULT_EVAL_TYPES)
    if req.expected_label is not None:
        types.append("classification")
    elif req.expected_fields is not None:
        types.append("field_accuracy")
    elif req.expected_output is not None:
        types.append("normalized_match")
    if req.expected_schema is not None:
        types.append("json_schema")
    if req.expected_tools:
        types.append("tool_usage")
    return types


def run_eval(
    db: Session,
    store: TraceStore,
    run_id: uuid.UUID,
    request: EvalRequest,
) -> list[EvalResultResponse]:
    run = RunRepository(db).get(run_id)
    if run is None:
        raise RunNotFoundError(str(run_id))
    if run.status not in ("completed", "failed"):
        raise RunNotEvaluatableError(run.status)

    eval_types = request.eval_types or _default_types(request)
    unknown = [t for t in eval_types if t not in EVAL_TYPES]
    if unknown:
        raise UnknownEvalTypeError(", ".join(unknown))

    # Routing stats are updated once per run, when it first receives a
    # QUALITY evaluation. Runs without a quality signal never update the router
    # (missing feedback is not treated as a neutral reward).
    prior_quality = db.scalar(
        select(func.count())
        .select_from(EvalResult)
        .where(EvalResult.run_id == run_id, EvalResult.eval_type.in_(QUALITY_EVAL_TYPES))
    )

    # Trace events are needed for tool_usage and for routing-stats updates.
    store.ensure_ready()
    events = _rows_to_dicts(store.get_events_by_run_id(run_id))

    rows: list[EvalResult] = []
    for eval_type in eval_types:
        fields = EVALUATORS[eval_type](run, events, request)
        row = EvalResult(
            run_id=run.id,
            workflow_id=run.workflow_id,
            workflow_version_id=run.workflow_version_id,
            eval_type=eval_type,
            **fields,
        )
        db.add(row)
        rows.append(row)

    db.commit()
    for row in rows:
        db.refresh(row)

    if not prior_quality and any(r.eval_type in QUALITY_EVAL_TYPES for r in rows):
        routing_service.update_routing_stats_from_run(db, run, rows, events)
        db.commit()

    return [_to_response(r) for r in rows]


def list_evals(db: Session, run_id: uuid.UUID) -> list[EvalResultResponse]:
    stmt = (
        select(EvalResult)
        .where(EvalResult.run_id == run_id)
        .order_by(EvalResult.created_at.desc())
    )
    return [_to_response(r) for r in db.scalars(stmt)]


def get_eval(db: Session, eval_id: uuid.UUID) -> EvalResultResponse | None:
    row = db.get(EvalResult, eval_id)
    return _to_response(row) if row is not None else None
