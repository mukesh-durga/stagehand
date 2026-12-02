"""Routing statistics endpoints and eval-driven rewards (Phase 18: decision log).

The worker writes one routing_decisions row per adaptive decision; these tests
insert those rows directly (as the worker would) and drive the API."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_trace_store
from app.db.models.routing import ModelRoutingStats, RoutingDecision
from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow, WorkflowVersion
from app.main import app
from app.services import routing_service

VECTORS = Path(__file__).resolve().parents[3] / "infra" / "reward_vectors.json"


class FakeTraceStore:
    def __init__(self, by_run: dict[str, list[tuple[Any, ...]]] | None = None):
        self.by_run = by_run or {}

    def ensure_ready(self) -> None:
        pass

    def get_events_by_run_id(self, run_id: Any) -> list[tuple[Any, ...]]:
        return self.by_run.get(str(run_id), [])

    def insert_event(self, event: Any) -> None:
        pass

    def insert_events(self, events: list[Any]) -> None:
        pass


@pytest.fixture(autouse=True)
def _ch():
    app.dependency_overrides[get_trace_store] = lambda: FakeTraceStore()
    yield
    app.dependency_overrides.pop(get_trace_store, None)


def _use_ch(by_run):
    app.dependency_overrides[get_trace_store] = lambda: FakeTraceStore(by_run)


def _make_run(db_session, **fields):
    wf = Workflow(name="t", owner_id=db_session.info.get("test_user_id"))
    db_session.add(wf)
    db_session.flush()
    version = WorkflowVersion(
        workflow_id=wf.id, version_number=1, graph_json={"nodes": [], "edges": []}
    )
    db_session.add(version)
    db_session.flush()
    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=version.id,
        status=fields.pop("status", "completed"),
        input_json=fields.pop("input_json", {}),
        **fields,
    )
    db_session.add(run)
    db_session.flush()
    return run


def _decision(db_session, run, route_key, selected_model, *, outcome="completed", latency_ms=100,
              tokens=0, reward=None, answered_by=None, policy="ucb1") -> RoutingDecision:
    """A decision as the worker records it after the step finished."""
    row = RoutingDecision(
        run_id=run.id, node_id=f"ag{uuid.uuid4().hex[:6]}", workflow_id=run.workflow_id,
        workflow_version_id=run.workflow_version_id, route_key=route_key, policy=policy,
        selected_model=selected_model, outcome=outcome, answered_by=answered_by or selected_model,
        latency_ms=latency_ms, input_tokens=tokens, output_tokens=0, cost_usd=0.0,
        reward=reward, quality=None if reward is None else reward,
    )
    if reward is not None:
        from datetime import datetime, timezone
        row.observed_at = datetime.now(timezone.utc)
    db_session.add(row)
    db_session.flush()
    return row


# --- endpoints ---

def test_routing_stats_empty_list(client: TestClient) -> None:
    resp = client.get("/routing/stats")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_routing_stats_by_route_key_empty(client: TestClient) -> None:
    resp = client.get("/routing/stats/unknown:key:node")
    assert resp.status_code == 200
    assert resp.json() == []


def test_routing_stats_returns_row(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    for r in (0.6, 0.8, 1.0):
        _decision(db_session, run, "wf:ver:ag1", "mock-cheap", reward=r)
    _decision(db_session, run, "wf:ver:ag1", "mock-cheap")  # still waiting for quality
    rows = client.get("/routing/stats", params={"route_key": "wf:ver:ag1"}).json()
    assert len(rows) == 1
    assert rows[0]["model_name"] == "mock-cheap"
    assert rows[0]["pulls"] == 3
    assert rows[0]["average_reward"] == pytest.approx(0.8)
    assert rows[0]["pending"] == 1 and rows[0]["policy"] == "ucb1"


# --- eval updates routing stats ---

def test_eval_updates_routing_stats(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100, estimated_cost_usd=0.0, output_json={"x": 1})
    route_key = f"{run.workflow_id}:{run.workflow_version_id}:ag1"
    _decision(db_session, run, route_key, "mock-cheap")

    resp = client.post(
        f"/runs/{run.id}/eval",
        json={"eval_types": ["latency", "cost", "exact_match"], "expected_output": {"x": 1}},
    )
    assert resp.status_code == 201

    stats = client.get("/routing/stats", params={"route_key": route_key}).json()
    assert len(stats) == 1
    s = stats[0]
    assert s["model_name"] == "mock-cheap"
    assert s["pulls"] == 1
    # quality 1.0; latency 1 - 100/8000; resource 1 - 0/1000 tokens (local, $0)
    assert s["average_quality_score"] == 1.0
    assert s["average_reward"] == pytest.approx(0.7 + 0.2 * (1 - 100 / 8000) + 0.1, abs=1e-6)


def test_eval_without_quality_signal_does_not_update_router(client: TestClient, db_session) -> None:
    """Latency/cost alone are not quality: missing feedback must not count as a pull."""
    run = _make_run(db_session, total_latency_ms=100, output_json={"x": 1})
    route_key = f"{run.workflow_id}:{run.workflow_version_id}:ag1"
    _decision(db_session, run, route_key, "mock-cheap")
    client.post(f"/runs/{run.id}/eval", json={"eval_types": ["latency", "cost"]})
    [row] = client.get("/routing/stats", params={"route_key": route_key}).json()
    assert row["pulls"] == 0 and row["pending"] == 1  # decided, but not an observation
    # A later quality eval (delayed feedback) then updates the router exactly once.
    client.post(f"/runs/{run.id}/eval", json={"eval_types": ["exact_match"], "expected_output": {"x": 1}})
    assert client.get("/routing/stats", params={"route_key": route_key}).json()[0]["pulls"] == 1


def test_repeated_eval_does_not_double_count(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100, output_json={"x": 1})
    route_key = f"{run.workflow_id}:{run.workflow_version_id}:ag1"
    _decision(db_session, run, route_key, "mock-cheap")

    body = {"eval_types": ["exact_match"], "expected_output": {"x": 1}}
    client.post(f"/runs/{run.id}/eval", json=body)
    client.post(f"/runs/{run.id}/eval", json=body)

    stats = client.get("/routing/stats", params={"route_key": route_key}).json()
    assert stats[0]["pulls"] == 1  # only the first quality eval counted


def test_eval_without_routing_decision_no_stats(client: TestClient, db_session) -> None:
    run = _make_run(db_session, total_latency_ms=100)
    # no routing decision recorded for this run
    client.post(f"/runs/{run.id}/eval", json={"eval_types": ["latency"]})
    # No stats created for this run's workflow.
    stats = client.get("/routing/stats", params={"workflow_id": str(run.workflow_id)}).json()
    assert stats == []


def test_reset_routing_stats(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    db_session.add(
        ModelRoutingStats(
            workflow_id=run.workflow_id, route_key="rk", model_name="m",
            pulls=1, total_reward=0.5, average_reward=0.5,
        )
    )
    _decision(db_session, run, "rk", "m", reward=0.5)
    db_session.flush()
    resp = client.post("/routing/stats/reset")
    assert resp.status_code == 200
    assert resp.json()["deleted"] >= 2
    assert client.get("/routing/stats", params={"route_key": "rk"}).json() == []


# --- Phase 18 ---


def test_reward_matches_shared_vectors() -> None:
    for v in json.loads(VECTORS.read_text())["vectors"]:
        got = routing_service.step_reward(v["quality"], v["latency_ms"], v["tokens"], v["cost_usd"])
        assert got == pytest.approx(v["reward"], abs=1e-9)


def test_failed_and_unavailable_steps_get_no_quality_credit(client: TestClient, db_session) -> None:
    """A-EV-6: the run's quality goes only to decisions whose model answered."""
    run = _make_run(db_session, output_json={"x": 1})
    rk = f"{run.workflow_id}:{run.workflow_version_id}:ag1"
    failed = _decision(db_session, run, rk, "mock-cheap", outcome="failed", reward=0.0,
                       answered_by="mock-strong")
    down = _decision(db_session, run, rk, "mock-strong", outcome="unavailable")
    ok = _decision(db_session, run, rk, "mock-cheap", latency_ms=400, tokens=200)
    client.post(f"/runs/{run.id}/eval", json={"eval_types": ["exact_match"], "expected_output": {"x": 1}})
    for row in (failed, down, ok):
        db_session.refresh(row)
    assert failed.reward == 0.0 and down.reward is None
    assert ok.reward == pytest.approx(0.7 + 0.2 * (1 - 400 / 8000) + 0.1 * (1 - 200 / 1000), abs=1e-6)


def test_per_step_latency_not_whole_run_latency(client: TestClient, db_session) -> None:
    """A-EV-5: two routed steps of one run are rewarded on their own latency."""
    run = _make_run(db_session, total_latency_ms=9000, output_json={"x": 1})
    rk = f"{run.workflow_id}:{run.workflow_version_id}"
    fast = _decision(db_session, run, rk + ":a", "mock-cheap", latency_ms=200)
    slow = _decision(db_session, run, rk + ":b", "mock-strong", latency_ms=6000)
    client.post(f"/runs/{run.id}/eval", json={"eval_types": ["exact_match"], "expected_output": {"x": 1}})
    db_session.refresh(fast)
    db_session.refresh(slow)
    assert fast.reward > slow.reward > 0.7
