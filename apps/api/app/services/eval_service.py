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

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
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


def _tool_sequence(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    """Expected tools in the expected ORDER (a subsequence of what ran), plus
    unnecessary and rejected calls. ``tool_usage`` only checks coverage."""
    expected = req.expected_tools or []
    ran = [e.get("tool_name") for e in sorted(events, key=lambda e: e.get("seq") or 0)
           if e.get("event_type") == "tool_completed" and e.get("tool_name")]
    rejected = sum(1 for e in events if e.get("event_type") == "tool_request_rejected")
    it = iter(ran)
    in_order = all(any(t == r for r in it) for t in expected)
    unnecessary = sum(1 for t in ran if t not in expected) + max(
        0, sum(1 for t in ran if t in expected) - len(expected))
    score = 1.0 if in_order and unnecessary == 0 and rejected == 0 else 0.0
    return {
        "success_score": score,
        "quality_score": score,
        "tool_correctness_score": 1.0 if in_order else 0.0,
        "passed": score == 1.0,
        "feedback": f"ran {ran}; expected order {expected}; unnecessary {unnecessary}; rejected {rejected}",
        "metadata_json": {"ran": ran, "expected": expected, "in_order": in_order,
                          "unnecessary_calls": unnecessary, "rejected_requests": rejected},
    }


def _keyword_coverage(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    """Share of expected keywords present, halved when the answer exceeds the
    word limit by more than 20%. Same formula as the offline summary scorer
    (apps/worker/evals/scorers.score_summary)."""
    keywords = req.expected_keywords or []
    text = _output_text(run)
    low = text.lower()
    found = [k for k in keywords if k.lower() in low]
    recall = len(found) / len(keywords) if keywords else 0.0
    words = len(text.split())
    within = req.max_words is None or words <= req.max_words * 1.2
    score = recall if within else recall * 0.5
    return {
        "success_score": score,
        "quality_score": score,
        "format_score": 1.0 if within else 0.0,
        "passed": score == 1.0,
        "feedback": f"{len(found)}/{len(keywords)} keywords; {words} words",
        "metadata_json": {"found": found, "missing": [k for k in keywords if k not in found], "words": words},
    }


_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUMBER.findall(text or ""):
        try:
            out.add(f"{float(m.replace(',', '')):g}")
        except ValueError:
            pass
    return out


def _grounding(run: WorkflowRun, events: list[dict], req: EvalRequest) -> dict[str, Any]:
    """Required facts present AND no number in the answer that the supplied
    context (or the run input) does not contain: an invented value fails."""
    text = _output_text(run)
    source = (req.context or "") + " " + json.dumps(run.input_json or {}, default=str)
    unsupported = sorted(_numbers(text) - _numbers(source))
    keywords = req.expected_keywords or []
    found = [k for k in keywords if k.lower() in text.lower()]
    coverage = len(found) / len(keywords) if keywords else 1.0
    score = coverage if not unsupported else 0.0
    return {
        "success_score": score,
        "quality_score": score,
        "passed": score == 1.0,
        "feedback": f"{len(found)}/{len(keywords)} facts; unsupported numbers {unsupported}",
        "metadata_json": {"unsupported_numbers": unsupported, "found": found},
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


# The judge makes two hosted-model calls of at most 96 output tokens each.
JUDGE_CALLS = 2
JUDGE_OUTPUT_TOKENS = 96


def _charge_judge(db: Session, run: WorkflowRun) -> None:
    """LLM-as-judge runs on the hosted model, so it counts against the run
    owner's daily inference and token quotas (audit Q-3; before, only the
    30/min eval rate limit bounded it). Raises QuotaExceededError (429)."""
    from app.core import quota_ledger as ledger
    from app.db.models.workflow import Workflow
    from app.services import quota_service

    owner = db.scalar(select(Workflow.owner_id).where(Workflow.id == run.workflow_id))
    prompt_tokens = (len(json.dumps(run.input_json or {})) + len(_output_text(run))) // 4 + 200
    for metric, amount in (("inference_requests", JUDGE_CALLS),
                           ("tokens", JUDGE_CALLS * (prompt_tokens + JUDGE_OUTPUT_TOKENS))):
        sc = quota_service.scopes(db, owner, metric)
        if sc:
            ledger.charge(db, reservation_id=f"judge:{metric}:{uuid.uuid4()}", metric=metric, amount=amount,
                          scopes=sc)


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
    "tool_sequence": _tool_sequence,
    "keyword_coverage": _keyword_coverage,
    "grounding": _grounding,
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
    if req.expected_keywords:
        types.append("grounding" if req.context else "keyword_coverage")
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

    if "llm_as_judge" in eval_types and get_settings().judge_model:
        _charge_judge(db, run)

    # Trace events are needed for tool_usage.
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

    # Idempotent: decisions that already have a reward are not touched, so a
    # later eval never re-counts (the first quality-bearing eval decides).
    if any(r.eval_type in QUALITY_EVAL_TYPES for r in rows):
        routing_service.update_routing_from_eval(db, run, rows)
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
