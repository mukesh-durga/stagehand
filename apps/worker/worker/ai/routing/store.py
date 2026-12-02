"""Persistence for routing decisions and the statistics policies read (Phase 18).

Every adaptive decision is a ``routing_decisions`` row keyed by (run_id,
node_id). The row's life:

  decide    (worker, before the call)  outcome='pending', reward NULL
  finish    (worker, after the step)   completed | failed | unavailable | aborted
                                       failed  -> reward 0 now
  evaluate  (API, POST /runs/{id}/eval) completed rows get quality + reward

Statistics are computed from rows with a reward, per (route_key, policy):
different policies on the same step never share evidence, and an experiment
can isolate itself by route key. Writes are single statements guarded by the
row's state (``WHERE reward IS NULL``), so a repeated or concurrent eval
cannot count twice (audit A-EV-7). A step that is re-executed after a crash
reuses its recorded decision instead of drawing again.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from worker.ai.routing.policies import Arm, Decision, DiscountedUCB, Policy, SlidingWindowUCB
from worker.ai.routing.reward import FAILED_REWARD, RewardConfig

OUTCOMES = ("completed", "failed", "unavailable", "aborted")


def _observations(db: Session, route_key: str, policy: Policy) -> list[tuple[str, float]]:
    """(model, reward) newest first, limited to what the policy's view needs."""
    limit = None
    if isinstance(policy, SlidingWindowUCB):
        limit = policy.window
    elif isinstance(policy, DiscountedUCB):
        limit = policy.horizon()
    sql = ("SELECT selected_model, reward FROM routing_decisions "
           "WHERE route_key = :rk AND policy = :p AND reward IS NOT NULL "
           "ORDER BY observed_at DESC, id DESC")
    params: dict[str, Any] = {"rk": route_key, "p": policy.name}
    if limit is not None:
        sql += " LIMIT :lim"
        params["lim"] = limit
    return [(m, float(r)) for m, r in db.execute(text(sql), params)]


def aggregate(observations: list[tuple[str, float]], policy: Policy,
              candidates: list[str]) -> dict[str, Arm]:
    """Per-model (n, mean) from (model, reward) observations, newest first,
    as the policy's view sees them. Shared by the SQL store and the
    simulator, so simulated and production statistics cannot diverge."""
    gamma = policy.gamma if isinstance(policy, DiscountedUCB) else 1.0
    if isinstance(policy, SlidingWindowUCB):
        observations = observations[: policy.window]
    elif isinstance(policy, DiscountedUCB):
        observations = observations[: policy.horizon()]
    sums: dict[str, list[float]] = {m: [0.0, 0.0] for m in candidates}
    for age, (m, r) in enumerate(observations):
        if m in sums:
            w = gamma ** age
            sums[m][0] += w
            sums[m][1] += w * r
    return {m: Arm(n=w, mean=s / w if w > 0 else 0.0) for m, (w, s) in sums.items()}


def load_arms(db: Session | None, route_key: str, policy: Policy, candidates: list[str], *,
              pending_ttl_s: float, unavailable_cooldown_s: float) -> dict[str, Arm]:
    arms = {m: Arm() for m in candidates}
    if db is None:
        return arms

    if policy.view == "all":
        rows = db.execute(text(
            "SELECT selected_model, count(*), avg(reward) FROM routing_decisions "
            "WHERE route_key = :rk AND policy = :p AND reward IS NOT NULL GROUP BY selected_model"
        ), {"rk": route_key, "p": policy.name})
        for m, n, mean in rows:
            if m in arms:
                arms[m].n, arms[m].mean = float(n), float(mean)
    else:
        for m, a in aggregate(_observations(db, route_key, policy), policy, candidates).items():
            arms[m].n, arms[m].mean = a.n, a.mean

    for m, n in db.execute(text(
        "SELECT selected_model, count(*) FROM routing_decisions "
        "WHERE route_key = :rk AND policy = :p AND reward IS NULL AND outcome IN ('pending', 'completed') "
        "AND decided_at > clock_timestamp() - make_interval(secs => :ttl) GROUP BY selected_model"
    ), {"rk": route_key, "p": policy.name, "ttl": pending_ttl_s}):
        if m in arms:
            arms[m].pending = int(n)

    # Availability is a property of the model server, not of the route: use
    # the latest finished outcome of each model anywhere.
    for m, outcome in db.execute(text(
        "SELECT DISTINCT ON (selected_model) selected_model, outcome FROM routing_decisions "
        "WHERE selected_model = ANY(:ms) AND finished_at > clock_timestamp() - make_interval(secs => :cd) "
        "AND outcome IN ('completed', 'failed', 'unavailable') "
        "ORDER BY selected_model, finished_at DESC"
    ), {"ms": list(candidates), "cd": unavailable_cooldown_s}):
        if m in arms:
            arms[m].unavailable = outcome == "unavailable"
    return arms


def record_decision(db: Session, *, run_id: Any, node_id: str, workflow_id: Any,
                    workflow_version_id: Any, route_key: str, policy: Policy,
                    candidates: list[str], decision: Decision) -> tuple[str, bool]:
    """Insert the decision; if this step already has one (re-execution after a
    crash), return that instead. Returns (selected_model, reused)."""
    import json

    inserted = db.execute(text(
        "INSERT INTO routing_decisions (id, run_id, node_id, workflow_id, workflow_version_id, route_key, "
        "policy, policy_params, candidates, selected_model, reason, scores) VALUES (:id, :run, :node, :wf, "
        ":ver, :rk, :p, CAST(:pp AS jsonb), CAST(:cands AS jsonb), :sel, :reason, CAST(:scores AS jsonb)) "
        "ON CONFLICT (run_id, node_id) DO NOTHING RETURNING selected_model"
    ), {"id": uuid.uuid4(), "run": _uuid(run_id), "node": node_id, "wf": _uuid(workflow_id),
        "ver": _uuid(workflow_version_id), "rk": route_key, "p": policy.name,
        "pp": json.dumps(policy.params()), "cands": json.dumps(candidates), "sel": decision.model,
        "reason": decision.reason[:255], "scores": json.dumps(decision.scores)}).scalar()
    if inserted is not None:
        return inserted, False
    existing = db.execute(text(
        "SELECT selected_model FROM routing_decisions WHERE run_id = :run AND node_id = :node"
    ), {"run": _uuid(run_id), "node": node_id}).scalar_one()
    return existing, True


def record_outcome(db: Session, *, run_id: Any, node_id: str, outcome: str, answered_by: str | None,
                   latency_ms: int, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    """The step finished. A failed call is an observation now (reward 0); a
    completed one waits for quality. Only a pending decision is updated."""
    if outcome not in OUTCOMES:
        raise ValueError(outcome)
    failed = outcome == "failed"
    db.execute(text(
        "UPDATE routing_decisions SET outcome = :o, answered_by = :ans, latency_ms = :lat, "
        "input_tokens = :it, output_tokens = :ot, cost_usd = :cost, finished_at = clock_timestamp(), "
        "quality = CASE WHEN :failed THEN 0.0 ELSE quality END, "
        "reward = CASE WHEN :failed THEN :fr ELSE reward END, "
        "observed_at = CASE WHEN :failed THEN clock_timestamp() ELSE observed_at END "
        "WHERE run_id = :run AND node_id = :node AND outcome = 'pending'"
    ), {"o": outcome, "ans": answered_by, "lat": int(latency_ms), "it": int(input_tokens),
        "ot": int(output_tokens), "cost": float(cost_usd), "failed": failed, "fr": FAILED_REWARD,
        "run": _uuid(run_id), "node": node_id})


def record_quality(db: Session, run_id: Any, quality: float, reward: RewardConfig) -> int:
    """Attach a run's eval quality to its completed, unrewarded decisions.

    The API's eval path does the same with its copy of the reward function
    (``app.services.routing_service``); this one serves experiments and tests.
    Returns the number of decisions that received a reward."""
    rows = db.execute(text(
        "SELECT id, latency_ms, input_tokens, output_tokens, cost_usd FROM routing_decisions "
        "WHERE run_id = :run AND outcome = 'completed' AND reward IS NULL"
    ), {"run": _uuid(run_id)}).all()
    n = 0
    for rid, lat, it, ot, cost in rows:
        r = reward(quality, lat or 0, (it or 0) + (ot or 0), cost or 0.0)
        n += db.execute(text(
            "UPDATE routing_decisions SET quality = :q, reward = :r, observed_at = clock_timestamp() "
            "WHERE id = :id AND reward IS NULL"
        ), {"q": quality, "r": r, "id": rid}).rowcount
    return n


def _uuid(v: Any) -> uuid.UUID | None:
    if v is None or isinstance(v, uuid.UUID):
        return v
    try:
        return uuid.UUID(str(v))
    except ValueError:
        return None
