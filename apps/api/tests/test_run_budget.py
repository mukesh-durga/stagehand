"""Run budget exposure and run-config validation (runtime upgrade phase 1)."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models.run import WorkflowRun

from .conftest import FakeRedis
from .test_runs import _create_workflow


def test_run_config_persisted_on_create(client: TestClient, fake_redis: FakeRedis) -> None:
    wf = _create_workflow(client)
    body = client.post(
        f"/workflows/{wf['id']}/run",
        json={"input": {}, "run_config": {"max_cost_usd": 0.05, "max_tokens": 2000}},
    ).json()
    assert body["run_config"] == {
        "max_concurrency": 4,
        "max_tokens": 2000,
        "max_steps": 25,
        "max_cost_usd": 0.05,
        "max_runtime_seconds": 120,
    }
    # Before the worker runs, the budget view is derived from configured limits.
    assert body["budget"]["limit_usd"] == 0.05
    assert body["budget"]["consumed_usd"] == 0.0
    assert body["budget"]["remaining_usd"] == 0.05
    assert body["budget"]["limit_tokens"] == 2000
    assert body["termination_reason"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"max_cost_usd": -1},
        {"max_cost_usd": 1000},
        {"max_steps": 0},
        {"max_runtime_seconds": 100000},
        {"max_tokens": 0},
    ],
)
def test_run_config_bounds_rejected(client: TestClient, fake_redis: FakeRedis, bad) -> None:
    wf = _create_workflow(client)
    resp = client.post(f"/workflows/{wf['id']}/run", json={"input": {}, "run_config": bad})
    assert resp.status_code == 422


def test_budget_snapshot_and_reason_exposed(
    client: TestClient, fake_redis: FakeRedis, db_session: Session
) -> None:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    run = db_session.get(WorkflowRun, uuid.UUID(run_id))
    run.status = "failed"
    run.termination_reason = "budget_exceeded"
    run.budget_json = {
        "limit_usd": 0.01,
        "limit_tokens": None,
        "consumed_usd": 0.0095,
        "consumed_tokens": 1200,
        "reserved_usd": 0.0,
        "overrun_usd": 0.0,
        "cost_sources": ["simulated"],
    }
    db_session.commit()

    body = client.get(f"/runs/{run_id}").json()
    assert body["termination_reason"] == "budget_exceeded"
    b = body["budget"]
    assert b["consumed_usd"] == 0.0095
    assert b["remaining_usd"] == pytest.approx(0.0005)
    assert b["utilization"] == pytest.approx(0.95)
    assert b["cost_sources"] == ["simulated"]


def test_replay_inherits_original_limits(client: TestClient, fake_redis: FakeRedis) -> None:
    wf = _create_workflow(client)
    original = client.post(
        f"/workflows/{wf['id']}/run",
        json={"input": {}, "run_config": {"max_cost_usd": 0.02}},
    ).json()
    replay = client.post(f"/runs/{original['id']}/replay").json()
    assert replay["run_config"]["max_cost_usd"] == 0.02


def test_dispatch_marks_outbox_row(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    wf = _create_workflow(client)
    body = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()
    assert body["dispatched_at"] is not None
    assert len(fake_redis.jobs()) == 1


def test_xadd_failure_leaves_run_queued_for_sweeper(
    client: TestClient, fake_redis: FakeRedis, db_session: Session
) -> None:
    fake_redis.fail_xadd = True
    wf = _create_workflow(client)
    resp = client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert resp.status_code == 201  # the run exists; dispatch is recovered later
    body = resp.json()
    assert body["status"] == "queued"
    assert body["dispatched_at"] is None
    assert fake_redis.jobs() == []


def test_node_executions_endpoint(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    from app.db.models.run import NodeExecution

    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    run = db_session.get(WorkflowRun, uuid.UUID(run_id))
    db_session.add(
        NodeExecution(
            run_id=run.id,
            workflow_version_id=run.workflow_version_id,
            node_id="in1",
            node_type="input",
            invocation_id=f"{run.id}:in1",
            status="completed",
            attempt_count=2,
            attempts_json=[{"status": "interrupted"}, {"status": "completed"}],
            depends_on=[],
            output_json={"x": 1},
            checkpoint_json={},
            fencing_token=2,
        )
    )
    db_session.commit()
    nodes = client.get(f"/runs/{run_id}/nodes").json()
    assert nodes[0]["node_id"] == "in1"
    assert nodes[0]["attempt_count"] == 2
    assert [a["status"] for a in nodes[0]["attempts"]] == ["interrupted", "completed"]
    assert client.get(f"/runs/{uuid.uuid4()}/nodes").status_code == 404
