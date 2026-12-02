"""Adaptive model routing: policies, decision log, rewards (Phase 18).

Replaces the pre-Phase-18 test_ucb.py; its cases are kept below (cold start
order, UCB choice and formula, routing_decision trace, fixed policies bypass
routing) against the new policy interface.
"""

import json
import math
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from worker.ai.providers.mock_provider import MockModelProvider
from worker.ai.providers.ollama_provider import ModelNotAvailableError
from worker.ai.routing import store
from worker.ai.routing.policies import (
    Arm,
    DiscountedUCB,
    PolicyConfigError,
    Rule,
    SlidingWindowUCB,
    UCB1,
    build_policy,
    compute_ucb_score,
)
from worker.ai.routing.reward import RewardConfig
from worker.db import SessionLocal
from worker.engine.context import ExecutionContext
from worker.engine.nodes import agent_node
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.trace_emitter import TraceEmitter
from worker.models import RoutingDecision

C = ["mock-cheap", "mock-strong"]
LABELS = {"cheap": "mock-cheap", "strong": "mock-strong"}
VECTORS = Path(__file__).resolve().parents[3] / "infra" / "reward_vectors.json"
TTL = {"pending_ttl_s": 900, "unavailable_cooldown_s": 60}


# --- policies (pure) -----------------------------------------------------------------


def test_selects_untried_cheap_first():
    d = UCB1().select({}, C, LABELS)
    assert d.model == "mock-cheap" and d.scores == {} and "untried" in d.reason


def test_selects_untried_strong_after_cheap():
    d = UCB1().select({"mock-cheap": Arm(n=1, mean=0.9)}, C, LABELS)
    assert d.model == "mock-strong" and "untried" in d.reason


def test_chooses_higher_ucb_when_both_tried():
    arms = {"mock-cheap": Arm(n=10, mean=0.5), "mock-strong": Arm(n=10, mean=0.8)}
    d = UCB1().select(arms, C, LABELS)
    assert d.model == "mock-strong"
    assert d.scores["mock-strong"] > d.scores["mock-cheap"]


def test_ucb_score_formula():
    score = compute_ucb_score(0.6, 4, 10, 1.0)
    assert abs(score - (0.6 + math.sqrt(math.log(11) / 4))) < 1e-9
    d = UCB1(1.0).select({"mock-cheap": Arm(n=4, mean=0.6), "mock-strong": Arm(n=6, mean=0.1)}, C, LABELS)
    assert d.scores["mock-cheap"] == pytest.approx(score, abs=1e-6)


def test_pending_decisions_spread_cold_start_exploration():
    """Delayed rewards: a decision awaiting its reward is not 'untried' any
    more, so concurrent cold-start runs do not all go to the same model."""
    assert UCB1().select({"mock-cheap": Arm(pending=1)}, C, LABELS).model == "mock-strong"
    # both pending, nothing observed: optimistic means, fewer pending wins
    d = UCB1().select({"mock-cheap": Arm(pending=3), "mock-strong": Arm(pending=1)}, C, LABELS)
    assert d.model == "mock-strong"


def test_pending_counts_shrink_the_exploration_bonus():
    arms = {"mock-cheap": Arm(n=5, mean=0.6), "mock-strong": Arm(n=5, mean=0.6, pending=20)}
    assert UCB1().select(arms, C, LABELS).model == "mock-cheap"


def test_unavailable_model_is_skipped_until_all_are_unavailable():
    arms = {"mock-cheap": Arm(n=10, mean=0.9, unavailable=True), "mock-strong": Arm(n=10, mean=0.1)}
    d = UCB1().select(arms, C, LABELS)
    assert d.model == "mock-strong" and "unavailable" in d.reason
    both = {m: Arm(n=10, mean=0.5, unavailable=True) for m in C}
    assert "all models" in UCB1().select(both, C, LABELS).reason


def test_rule_policy_matches_conditions_and_avoids_unavailable_models():
    pol = Rule([{"when": {"field": "task_type", "op": "in", "value": ["reasoning", "tool_calling"]},
                 "model": "strong"}], default="cheap")
    assert pol.select({}, C, LABELS, {"task_type": "reasoning"}).model == "mock-strong"
    assert pol.select({}, C, LABELS, {"task_type": "extraction"}).model == "mock-cheap"
    down = {"mock-strong": Arm(unavailable=True)}
    assert pol.select(down, C, LABELS, {"task_type": "reasoning"}).model == "mock-cheap"


@pytest.mark.parametrize("cfg", [
    {"type": "nope"}, {"type": "ucb1", "exploration": -1}, {"type": "discounted_ucb", "gamma": 1.0},
    {"type": "discounted_ucb", "gamma": "0.9"}, {"type": "sliding_window_ucb", "window": 1},
    {"type": "rule", "rules": [{"model": "strong"}]},
    {"type": "rule", "rules": [{"when": {"field": "x", "op": "regex", "value": 1}, "model": "strong"}]},
])
def test_invalid_policy_configs_are_rejected(cfg):
    with pytest.raises(PolicyConfigError):
        build_policy(cfg)


def test_policy_defaults_and_params():
    assert build_policy(None).name == "ucb1"
    assert build_policy(None, default_type="sliding_window_ucb").params() == {"exploration": 1.0, "window": 50}
    d = build_policy({"type": "discounted_ucb", "gamma": 0.9, "exploration": 0.5})
    assert d.params() == {"exploration": 0.5, "gamma": 0.9}
    assert 0.9 ** d.horizon() < 1e-4 <= 0.9 ** (d.horizon() - 1)


def test_reward_matches_shared_vectors():
    r = RewardConfig()
    for v in json.loads(VECTORS.read_text())["vectors"]:
        assert r(v["quality"], v["latency_ms"], v["tokens"], v["cost_usd"]) == pytest.approx(v["reward"], abs=1e-9)


# --- store (Postgres) ------------------------------------------------------------------


def _decide(db, rk, policy, model, run_id=None, node="ag"):
    run_id = run_id or uuid.uuid4()
    store.record_decision(db, run_id=run_id, node_id=node, workflow_id=None, workflow_version_id=None,
                          route_key=rk, policy=policy, candidates=C,
                          decision=type("D", (), {"model": model, "reason": "t", "scores": {}})())
    return run_id


def _observe(db, rk, policy, model, reward):
    run_id = _decide(db, rk, policy, model)
    store.record_outcome(db, run_id=run_id, node_id="ag", outcome="completed", answered_by=model,
                         latency_ms=0, input_tokens=0, output_tokens=0, cost_usd=0.0)
    db.execute(text("UPDATE routing_decisions SET reward = :r, quality = :r, observed_at = clock_timestamp() "
                    "WHERE run_id = :id"), {"r": reward, "id": run_id})
    return run_id


def test_stats_are_isolated_per_policy(db_session: Session):
    rk = f"rk-{uuid.uuid4()}"
    for _ in range(3):
        _observe(db_session, rk, UCB1(), "mock-cheap", 0.8)
    assert store.load_arms(db_session, rk, UCB1(), C, **TTL)["mock-cheap"].n == 3
    assert store.load_arms(db_session, rk, SlidingWindowUCB(window=10), C, **TTL)["mock-cheap"].n == 0


def test_sliding_window_sees_only_recent_observations(db_session: Session):
    rk, pol = f"rk-{uuid.uuid4()}", SlidingWindowUCB(window=4)
    for _ in range(6):
        _observe(db_session, rk, pol, "mock-cheap", 1.0)
    for _ in range(3):
        _observe(db_session, rk, pol, "mock-strong", 0.2)
    arms = store.load_arms(db_session, rk, pol, C, **TTL)
    assert arms["mock-strong"].n == 3 and arms["mock-cheap"].n == 1  # 3 + 1 = window
    assert arms["mock-strong"].mean == pytest.approx(0.2)


def test_discounted_view_weights_by_age(db_session: Session):
    rk, pol = f"rk-{uuid.uuid4()}", DiscountedUCB(gamma=0.5)
    _observe(db_session, rk, pol, "mock-cheap", 1.0)   # age 2
    _observe(db_session, rk, pol, "mock-cheap", 0.0)   # age 1
    _observe(db_session, rk, pol, "mock-strong", 1.0)  # age 0
    arms = store.load_arms(db_session, rk, pol, C, **TTL)
    assert arms["mock-cheap"].n == pytest.approx(0.5 + 0.25)
    assert arms["mock-cheap"].mean == pytest.approx(0.25 / 0.75)
    assert arms["mock-strong"].n == pytest.approx(1.0)


def test_pending_counts_expire_after_the_ttl(db_session: Session):
    rk = f"rk-{uuid.uuid4()}"
    _decide(db_session, rk, UCB1(), "mock-cheap")
    assert store.load_arms(db_session, rk, UCB1(), C, **TTL)["mock-cheap"].pending == 1
    expired = store.load_arms(db_session, rk, UCB1(), C, pending_ttl_s=0, unavailable_cooldown_s=60)
    assert expired["mock-cheap"].pending == 0


def test_failure_is_an_immediate_zero_reward_and_unavailability_is_not_a_reward(db_session: Session):
    rk = f"rk-{uuid.uuid4()}"
    a, b = _decide(db_session, rk, UCB1(), "mock-cheap"), _decide(db_session, rk, UCB1(), "mock-strong")
    common = {"latency_ms": 5, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.0}
    store.record_outcome(db_session, run_id=a, node_id="ag", outcome="failed", answered_by=None, **common)
    store.record_outcome(db_session, run_id=b, node_id="ag", outcome="unavailable", answered_by=None, **common)
    arms = store.load_arms(db_session, rk, UCB1(), C, **TTL)
    assert (arms["mock-cheap"].n, arms["mock-cheap"].mean) == (1, 0.0)
    assert arms["mock-strong"].n == 0 and arms["mock-strong"].unavailable
    after = store.load_arms(db_session, rk, UCB1(), C, pending_ttl_s=900, unavailable_cooldown_s=0)
    assert not after["mock-strong"].unavailable  # cooldown over


def test_recorded_decision_is_reused_on_re_execution(db_session: Session):
    rk, run_id = f"rk-{uuid.uuid4()}", uuid.uuid4()
    _decide(db_session, rk, UCB1(), "mock-strong", run_id=run_id)
    model, reused = store.record_decision(
        db_session, run_id=run_id, node_id="ag", workflow_id=None, workflow_version_id=None,
        route_key=rk, policy=UCB1(), candidates=C,
        decision=type("D", (), {"model": "mock-cheap", "reason": "", "scores": {}})())
    assert (model, reused) == ("mock-strong", True)


def test_concurrent_quality_updates_reward_each_decision_once():
    """Audit A-EV-7: evals of the same run racing must not double-count.

    Each decision is one row, so it cannot be counted twice whatever the
    interleaving; the ``reward IS NULL`` guard in the UPDATE additionally
    keeps the first quality (removing it does not fail this test: the race
    is timing-dependent)."""
    run_id, rk = uuid.uuid4(), f"rk-{uuid.uuid4()}"
    with SessionLocal() as db:
        _decide(db, rk, UCB1(), "mock-cheap", run_id=run_id)
        store.record_outcome(db, run_id=run_id, node_id="ag", outcome="completed", answered_by="mock-cheap",
                             latency_ms=10, input_tokens=5, output_tokens=5, cost_usd=0.0)
        db.commit()
    counts: list[int] = []
    barrier = threading.Barrier(4)

    def evaluate() -> None:
        with SessionLocal() as db:
            barrier.wait()
            counts.append(store.record_quality(db, run_id, 1.0, RewardConfig()))
            db.commit()

    threads = [threading.Thread(target=evaluate) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        assert sum(counts) == 1
        with SessionLocal() as db:
            assert store.load_arms(db, rk, UCB1(), C, **TTL)["mock-cheap"].n == 1
    finally:
        with SessionLocal() as db:
            db.execute(text("DELETE FROM routing_decisions WHERE route_key = :rk"), {"rk": rk})
            db.commit()


# --- adaptive agent node -----------------------------------------------------------------


def _context(db: Session, run_id: str | None = None) -> ExecutionContext:
    return ExecutionContext(
        run_id=run_id or str(uuid.uuid4()),
        workflow_id="wf",
        workflow_version_id="ver",
        input={"q": "x"},
        run_config={},
        max_steps=25,
        max_runtime_seconds=120,
        max_cost_usd=0.5,
        emitter=TraceEmitter("r", "wf", "ver"),
        db=db,
    )


def _row(db: Session, ctx: ExecutionContext) -> RoutingDecision:
    return db.scalars(select(RoutingDecision).where(RoutingDecision.run_id == uuid.UUID(ctx.run_id))).one()


def test_adaptive_node_emits_routing_decision(db_session: Session):
    ctx = _context(db_session)
    node = {"id": "ag1", "type": "agent", "config": {"modelPolicy": "adaptive"}}
    out = AgentNode().execute(node, ctx, ctx.input)
    types = [e.event_type for e in ctx.emitter.events]
    assert "routing_decision" in types
    # First decision with no stats -> cheap.
    assert out["model"] == "mock-cheap"
    decision = next(e for e in ctx.emitter.events if e.event_type == "routing_decision")
    assert decision.metadata_json["selected_model"] == "mock-cheap"
    assert decision.metadata_json["route_key"] == "wf:ver:ag1"
    assert decision.metadata_json["policy"] == "ucb1"
    row = _row(db_session, ctx)
    assert (row.selected_model, row.outcome, row.answered_by, row.reward) == (
        "mock-cheap", "completed", "mock-cheap", None)  # reward waits for quality
    assert row.input_tokens > 0 and row.latency_ms is not None


def test_cheap_policy_bypasses_ucb(db_session: Session):
    ctx = _context(db_session)
    node = {"id": "ag1", "type": "agent", "config": {"modelPolicy": "cheap"}}
    out = AgentNode().execute(node, ctx, ctx.input)
    assert out["model"] == "mock-cheap"
    assert "routing_decision" not in [e.event_type for e in ctx.emitter.events]


def test_strong_policy_bypasses_ucb(db_session: Session):
    ctx = _context(db_session)
    node = {"id": "ag1", "type": "agent", "config": {"modelPolicy": "strong"}}
    out = AgentNode().execute(node, ctx, ctx.input)
    assert out["model"] == "mock-strong"
    assert "routing_decision" not in [e.event_type for e in ctx.emitter.events]


def test_fallback_answer_is_not_credited_to_the_routed_model(db_session: Session):
    """Audit A-EV-6: the routed model failed and the fallback answered. The
    routed model gets reward 0; a later eval of the run must not reward it."""
    ctx = _context(db_session)
    node = {"id": "ag1", "type": "agent", "config": {
        "modelPolicy": "adaptive", "forceFailure": True, "maxRetries": 0, "fallbackModel": "strong"}}
    out = AgentNode().execute(node, ctx, ctx.input)
    assert out["model"] == "mock-strong"
    row = _row(db_session, ctx)
    assert (row.selected_model, row.outcome, row.answered_by, row.reward) == (
        "mock-cheap", "failed", "mock-strong", 0.0)
    assert store.record_quality(db_session, ctx.run_id, 1.0, RewardConfig()) == 0
    assert _row(db_session, ctx).reward == 0.0


def test_unavailable_model_is_recorded_and_avoided(db_session: Session, monkeypatch):
    class Missing(MockModelProvider):
        def generate(self, **kw):
            if kw["model"] == "mock-cheap":
                raise ModelNotAvailableError("model 'mock-cheap' not found")
            return super().generate(**kw)

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Missing())
    node = {"id": "ag1", "type": "agent", "config": {"modelPolicy": "adaptive", "maxRetries": 0}}
    ctx = _context(db_session)
    with pytest.raises(ModelNotAvailableError):
        AgentNode().execute(node, ctx, ctx.input)
    row = _row(db_session, ctx)
    assert (row.outcome, row.reward) == ("unavailable", None)
    ctx2 = _context(db_session)
    assert AgentNode().execute(node, ctx2, ctx2.input)["model"] == "mock-strong"
    meta = next(e for e in ctx2.emitter.events if e.event_type == "routing_decision").metadata_json
    assert meta["arms"]["mock-cheap"]["unavailable"] is True


def test_rule_policy_on_an_agent_step(db_session: Session):
    node = {"id": "ag1", "type": "agent", "config": {
        "modelPolicy": "adaptive", "inputTemplate": "{{question}}",
        "routingPolicy": {"type": "rule", "default": "cheap", "rules": [
            {"when": {"field": "task_type", "op": "eq", "value": "reasoning"}, "model": "strong"}]}}}
    ctx = _context(db_session)
    out = AgentNode().execute(node, ctx, {"task_type": "reasoning", "question": "why?"})
    assert out["model"] == "mock-strong"
    assert _row(db_session, ctx).policy == "rule"
    called = next(e for e in ctx.emitter.events if e.event_type == "model_called")
    assert called is not None


def test_contexts_without_a_database_still_route():
    ctx = ExecutionContext(run_id="probe", workflow_id="wf", workflow_version_id="v", input={},
                           run_config={}, max_steps=5, max_runtime_seconds=30, max_cost_usd=0.0)
    out = AgentNode().execute({"id": "a", "type": "agent", "config": {"modelPolicy": "adaptive"}}, ctx, "hi")
    assert out["model"] == "mock-cheap"


@pytest.mark.parametrize("policy", [UCB1(0.5), SlidingWindowUCB(0.5, 7), DiscountedUCB(0.5, 0.8)],
                         ids=lambda p: p.name)
def test_sql_statistics_match_the_shared_aggregation(db_session: Session, policy):
    """The simulator and offline replay use ``store.aggregate``; production
    reads Postgres. Same observations -> same per-model statistics."""
    import random as _random

    rng, rk, obs = _random.Random(3), f"rk-{uuid.uuid4()}", []
    for _ in range(25):
        m, r = rng.choice(C), round(rng.random(), 3)
        _observe(db_session, rk, policy, m, r)
        obs.append((m, r))
    sql = store.load_arms(db_session, rk, policy, C, **TTL)
    mem = store.aggregate(obs[::-1], policy, C)
    for m in C:
        assert sql[m].n == pytest.approx(mem[m].n) and sql[m].mean == pytest.approx(mem[m].mean)
