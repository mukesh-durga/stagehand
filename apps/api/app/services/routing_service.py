"""Routing stats: reward computation, stats updates from evals, and queries."""

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.eval import EvalResult
from app.db.models.routing import ModelRoutingStats
from app.db.models.run import WorkflowRun
from app.schemas.routing import RoutingStatResponse

QUALITY_TYPES = (
    "exact_match",
    "normalized_match",
    "classification",
    "field_accuracy",
    "json_schema",
    "tool_usage",
    "llm_as_judge",
)
W_QUALITY, W_LATENCY, W_RESOURCE = 0.7, 0.2, 0.1


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def compute_reward(eval_rows: list[EvalResult], run: WorkflowRun) -> tuple[float, float] | None:
    """Return (reward, quality), or None when no quality was measured.

    All terms are normalized to [0, 1] before weighting:
      quality  = mean of quality-bearing evaluators (reference-based preferred;
                 the LLM judge is used only when no reference-based score exists)
      latency  = 1 - min(1, latency_ms / REWARD_LATENCY_REF_MS)
      resource = 1 - min(1, cost / run budget)   when the run had a price,
                 1 - min(1, tokens / REWARD_TOKEN_REF) for $0 (local) runs.
    reward = 0.7 * quality + 0.2 * latency + 0.1 * resource
    """
    settings = get_settings()
    quality_rows = [r for r in eval_rows if r.eval_type in QUALITY_TYPES]
    reference = [r for r in quality_rows if r.eval_type != "llm_as_judge"]
    chosen = reference or quality_rows
    if not chosen:
        return None
    quality = _clamp(
        sum((r.quality_score if r.quality_score is not None else r.success_score) for r in chosen)
        / len(chosen)
    )

    latency_ms = float(run.total_latency_ms or 0)
    latency = 1 - min(1.0, latency_ms / settings.reward_latency_ref_ms)

    cost = float(run.estimated_cost_usd or 0.0)
    budget = float((run.run_config_json or {}).get("max_cost_usd") or 0.0)
    if cost > 0 and budget > 0:
        resource = 1 - min(1.0, cost / budget)
    else:
        tokens = float((run.total_input_tokens or 0) + (run.total_output_tokens or 0))
        resource = 1 - min(1.0, tokens / settings.reward_token_ref)

    reward = _clamp(W_QUALITY * quality + W_LATENCY * latency + W_RESOURCE * resource)
    return round(reward, 6), round(quality, 6)


def _upsert(
    db: Session,
    *,
    run: WorkflowRun,
    route_key: str,
    model_name: str,
    node_id: str,
    reward: float,
    quality: float,
) -> None:
    row = db.scalar(
        select(ModelRoutingStats).where(
            ModelRoutingStats.route_key == route_key,
            ModelRoutingStats.model_name == model_name,
        )
    )
    if row is None:
        row = ModelRoutingStats(
            workflow_id=run.workflow_id,
            workflow_version_id=run.workflow_version_id,
            node_id=node_id or None,
            model_name=model_name,
            route_key=route_key,
            pulls=0,
            total_reward=0.0,
            average_reward=0.0,
            total_latency_ms=0,
            average_latency_ms=0.0,
            total_cost_usd=0.0,
            average_cost_usd=0.0,
            total_quality_score=0.0,
            average_quality_score=0.0,
        )
        db.add(row)

    latency_ms = int(run.total_latency_ms or 0)
    cost = float(run.estimated_cost_usd or 0.0)

    row.pulls += 1
    row.total_reward += reward
    row.average_reward = row.total_reward / row.pulls
    row.total_latency_ms += latency_ms
    row.average_latency_ms = row.total_latency_ms / row.pulls
    row.total_cost_usd += cost
    row.average_cost_usd = row.total_cost_usd / row.pulls
    row.total_quality_score += quality
    row.average_quality_score = row.total_quality_score / row.pulls


def update_routing_stats_from_run(
    db: Session,
    run: WorkflowRun,
    eval_rows: list[EvalResult],
    events: list[dict[str, Any]],
) -> int:
    """Update routing stats for each routing_decision in the run's trace.

    Returns the number of routing decisions counted. Caller ensures this runs
    only once per run (on the first eval) to avoid double-counting.
    """
    decisions = [e for e in events if e.get("event_type") == "routing_decision"]
    if not decisions:
        return 0

    scored = compute_reward(eval_rows, run)
    if scored is None:
        return 0  # no quality signal: don't update the router
    reward, quality = scored
    counted = 0
    for d in decisions:
        meta = d.get("metadata_json") or {}
        route_key = meta.get("route_key") or ""
        selected = meta.get("selected_model") or d.get("model_name") or ""
        node_id = d.get("node_id") or meta.get("node_id") or ""
        if not route_key or not selected:
            continue
        _upsert(
            db,
            run=run,
            route_key=route_key,
            model_name=selected,
            node_id=node_id,
            reward=reward,
            quality=quality,
        )
        counted += 1
    return counted


# --- queries ---


def _to_response(row: ModelRoutingStats) -> RoutingStatResponse:
    return RoutingStatResponse.model_validate(row, from_attributes=True)


def list_stats(
    db: Session,
    *,
    workflow_id: uuid.UUID | None = None,
    workflow_version_id: uuid.UUID | None = None,
    node_id: str | None = None,
    route_key: str | None = None,
    workflow_ids: Any = None,
) -> list[RoutingStatResponse]:
    stmt = select(ModelRoutingStats)
    if workflow_ids is not None:  # owner scope (a subquery of owned workflow ids)
        stmt = stmt.where(ModelRoutingStats.workflow_id.in_(workflow_ids))
    if workflow_id is not None:
        stmt = stmt.where(ModelRoutingStats.workflow_id == workflow_id)
    if workflow_version_id is not None:
        stmt = stmt.where(ModelRoutingStats.workflow_version_id == workflow_version_id)
    if node_id is not None:
        stmt = stmt.where(ModelRoutingStats.node_id == node_id)
    if route_key is not None:
        stmt = stmt.where(ModelRoutingStats.route_key == route_key)
    stmt = stmt.order_by(
        ModelRoutingStats.route_key, ModelRoutingStats.average_reward.desc()
    )
    return [_to_response(r) for r in db.scalars(stmt)]


def get_stats_for_route(
    db: Session, route_key: str, workflow_ids: Any = None
) -> list[RoutingStatResponse]:
    return list_stats(db, route_key=route_key, workflow_ids=workflow_ids)


def reset_stats(db: Session, workflow_ids: Any = None) -> int:
    stmt = delete(ModelRoutingStats)
    if workflow_ids is not None:
        stmt = stmt.where(ModelRoutingStats.workflow_id.in_(workflow_ids))
    result = db.execute(stmt)
    db.commit()
    return result.rowcount or 0
