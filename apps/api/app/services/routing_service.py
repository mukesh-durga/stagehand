"""Routing feedback and statistics (Phase 18).

The worker records each adaptive routing decision in ``routing_decisions``,
together with its step's latency, tokens, cost and outcome. When a run is
evaluated, this module attaches the run's quality to its completed decisions
and computes their reward. Routing statistics are aggregates of those rows.

Before Phase 18, the whole-run reward was added to a per-model counter row. The
audit found three problems with that:
- the selected model was credited even when the fallback answered (A-EV-6);
- whole-run latency and cost relative to the run's budget were used (A-EV-5);
- the read-then-write counter update could double-count or lose updates (A-EV-7).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import String, case, delete, func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.eval import EvalResult
from app.db.models.routing import ModelRoutingStats, RoutingDecision
from app.db.models.run import WorkflowRun
from app.schemas.routing import RoutingStatResponse

QUALITY_TYPES = (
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
W_QUALITY, W_LATENCY, W_RESOURCE = 0.7, 0.2, 0.1


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def compute_quality(eval_rows: list[EvalResult]) -> float | None:
    """Mean of the quality-bearing evaluators, or None if none ran.

    Reference-based scores are preferred; the LLM judge is used only when no
    reference-based score exists (its agreement with references is weak, see
    docs/evals.md)."""
    quality_rows = [r for r in eval_rows if r.eval_type in QUALITY_TYPES]
    reference = [r for r in quality_rows if r.eval_type != "llm_as_judge"]
    chosen = reference or quality_rows
    if not chosen:
        return None
    return _clamp(
        sum((r.quality_score if r.quality_score is not None else r.success_score) for r in chosen)
        / len(chosen)
    )


def step_reward(quality: float, latency_ms: float, tokens: float, cost_usd: float = 0.0) -> float:
    """Reward of one routed step. Same definition as worker.ai.routing.reward
    (both are checked against infra/reward_vectors.json)."""
    s = get_settings()
    latency = 1 - min(1.0, max(0.0, latency_ms) / s.reward_latency_ref_ms)
    if cost_usd and cost_usd > 0:
        resource = 1 - min(1.0, cost_usd / s.reward_cost_ref_usd)
    else:
        resource = 1 - min(1.0, max(0.0, tokens) / s.reward_token_ref)
    reward = W_QUALITY * _clamp(quality) + W_LATENCY * latency + W_RESOURCE * resource
    return round(_clamp(reward), 6)


def update_routing_from_eval(db: Session, run: WorkflowRun, eval_rows: list[EvalResult]) -> int:
    """Give the run's completed, still-unrewarded decisions their quality and reward.

    Idempotent: a decision that already has a reward is never updated again,
    so repeated or concurrent evals count each decision once. Failed steps
    already carry reward 0, and steps whose model was unavailable or that
    were aborted get none. Returns the number of decisions rewarded."""
    quality = compute_quality(eval_rows)
    if quality is None:
        return 0  # latency/cost alone are not a quality signal
    rows = db.execute(
        select(RoutingDecision.id, RoutingDecision.latency_ms, RoutingDecision.input_tokens,
               RoutingDecision.output_tokens, RoutingDecision.cost_usd)
        .where(RoutingDecision.run_id == run.id, RoutingDecision.outcome == "completed",
               RoutingDecision.reward.is_(None))
    ).all()
    counted = 0
    for rid, lat, it, ot, cost in rows:
        reward = step_reward(quality, lat or 0, (it or 0) + (ot or 0), cost or 0.0)
        counted += db.execute(
            text("UPDATE routing_decisions SET quality = :q, reward = :r, observed_at = clock_timestamp() "
                 "WHERE id = :id AND reward IS NULL"),
            {"q": round(quality, 6), "r": reward, "id": rid},
        ).rowcount
    return counted


# --- queries ---


def list_stats(
    db: Session,
    *,
    workflow_id: uuid.UUID | None = None,
    workflow_version_id: uuid.UUID | None = None,
    node_id: str | None = None,
    route_key: str | None = None,
    workflow_ids: Any = None,
) -> list[RoutingStatResponse]:
    """Per (route, policy, model) aggregates of the decision log.

    ``pulls`` counts observations (decisions with a reward); averages are over
    those observations. ``pending`` and ``unavailable`` count the other
    decisions."""
    d = RoutingDecision
    observed = d.reward.isnot(None)

    def avg_obs(col):  # average over observed decisions only
        return func.avg(case((observed, col)))

    stmt = select(
        d.route_key, d.policy, d.selected_model,
        func.min(d.workflow_id.cast(String)).label("workflow_id"),
        func.min(d.workflow_version_id.cast(String)).label("workflow_version_id"),
        func.min(d.node_id).label("node_id"),
        func.count(case((observed, 1))).label("pulls"),
        func.coalesce(func.sum(d.reward), 0.0).label("total_reward"),
        func.coalesce(func.avg(d.reward), 0.0).label("average_reward"),
        func.coalesce(func.sum(case((observed, d.latency_ms))), 0).label("total_latency_ms"),
        func.coalesce(avg_obs(d.latency_ms), 0.0).label("average_latency_ms"),
        func.coalesce(func.sum(case((observed, d.cost_usd))), 0.0).label("total_cost_usd"),
        func.coalesce(avg_obs(d.cost_usd), 0.0).label("average_cost_usd"),
        func.coalesce(func.sum(d.quality), 0.0).label("total_quality_score"),
        func.coalesce(func.avg(d.quality), 0.0).label("average_quality_score"),
        func.count(case((d.reward.is_(None) & d.outcome.in_(("pending", "completed")), 1))).label("pending"),
        func.count(case((d.outcome == "failed", 1))).label("failures"),
        func.count(case((d.outcome == "unavailable", 1))).label("unavailable"),
        func.min(d.decided_at).label("created_at"),
        func.max(func.coalesce(d.observed_at, d.decided_at)).label("updated_at"),
    ).group_by(d.route_key, d.policy, d.selected_model)
    if workflow_ids is not None:  # owner scope (a subquery of owned workflow ids)
        stmt = stmt.where(d.workflow_id.in_(workflow_ids))
    if workflow_id is not None:
        stmt = stmt.where(d.workflow_id == workflow_id)
    if workflow_version_id is not None:
        stmt = stmt.where(d.workflow_version_id == workflow_version_id)
    if node_id is not None:
        stmt = stmt.where(d.node_id == node_id)
    if route_key is not None:
        stmt = stmt.where(d.route_key == route_key)
    stmt = stmt.order_by(d.route_key, d.policy, text("average_reward DESC"))
    out = []
    for r in db.execute(stmt).mappings():
        out.append(RoutingStatResponse(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"{r['route_key']}|{r['policy']}|{r['selected_model']}"),
            workflow_id=r["workflow_id"], workflow_version_id=r["workflow_version_id"],
            node_id=r["node_id"], model_name=r["selected_model"], route_key=r["route_key"],
            policy=r["policy"], pulls=r["pulls"], total_reward=float(r["total_reward"]),
            average_reward=float(r["average_reward"]), total_latency_ms=int(r["total_latency_ms"]),
            average_latency_ms=float(r["average_latency_ms"]), total_cost_usd=float(r["total_cost_usd"]),
            average_cost_usd=float(r["average_cost_usd"]),
            total_quality_score=float(r["total_quality_score"]),
            average_quality_score=float(r["average_quality_score"]), pending=r["pending"],
            failures=r["failures"], unavailable=r["unavailable"],
            created_at=r["created_at"], updated_at=r["updated_at"],
        ))
    return out


def get_stats_for_route(
    db: Session, route_key: str, workflow_ids: Any = None
) -> list[RoutingStatResponse]:
    return list_stats(db, route_key=route_key, workflow_ids=workflow_ids)


def reset_stats(db: Session, workflow_ids: Any = None) -> int:
    """Delete the routing history (decision log and legacy aggregates)."""
    deleted = 0
    for model in (RoutingDecision, ModelRoutingStats):
        stmt = delete(model)
        if workflow_ids is not None:
            stmt = stmt.where(model.workflow_id.in_(workflow_ids))
        deleted += db.execute(stmt).rowcount or 0
    db.commit()
    return deleted

