"""Admission control (HTTP 429), cancellation, and run concurrency config."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models.run import WorkflowRun
from app.services import run_service

from .conftest import FakeRedis, make_user
from .test_runs import _create_workflow


@pytest.fixture
def small_capacity(monkeypatch):
    def settings() -> Settings:
        return Settings(max_inflight_runs=2, max_active_runs_per_workflow=2, admission_retry_after_seconds=7)

    monkeypatch.setattr(run_service, "get_settings", settings)


def test_queue_full_returns_429_with_retry_after(client: TestClient, fake_redis: FakeRedis, small_capacity) -> None:
    wf = _create_workflow(client)
    for _ in range(2):
        assert client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).status_code == 201
    resp = client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "7"
    detail = resp.json()["detail"]
    assert detail["error"] == "queue_full"
    assert detail["capacity"] == 2 and detail["retry_after_seconds"] == 7
    assert len(fake_redis.jobs()) == 2  # nothing enqueued for the refused run


def test_capacity_frees_when_runs_finish(
    client: TestClient, fake_redis: FakeRedis, db_session: Session, small_capacity
) -> None:
    wf = _create_workflow(client)
    ids = [client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"] for _ in range(2)]
    run = db_session.get(WorkflowRun, uuid.UUID(ids[0]))
    run.status = "completed"
    db_session.commit()
    assert client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).status_code == 201


def test_replay_is_subject_to_admission(client: TestClient, fake_redis: FakeRedis, small_capacity) -> None:
    wf = _create_workflow(client)
    first = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()
    client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert client.post(f"/runs/{first['id']}/replay").status_code == 429


def test_cancel_queued_run_is_immediate(client: TestClient, fake_redis: FakeRedis) -> None:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    body = client.post(f"/runs/{run_id}/cancel").json()
    assert body["status"] == "cancelled"
    assert body["termination_reason"] == "cancelled"
    # Terminal runs cannot be cancelled again.
    assert client.post(f"/runs/{run_id}/cancel").status_code == 409


def test_cancel_running_run_requests_cooperative_stop(
    client: TestClient, fake_redis: FakeRedis, db_session: Session
) -> None:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    run = db_session.get(WorkflowRun, uuid.UUID(run_id))
    run.status = "running"
    db_session.commit()
    body = client.post(f"/runs/{run_id}/cancel").json()
    assert body["status"] == "running"  # the worker stops it at the next check
    db_session.refresh(run)
    assert run.cancel_requested_at is not None
    assert client.post(f"/runs/{uuid.uuid4()}/cancel").status_code == 404


def test_max_concurrency_config(client: TestClient, fake_redis: FakeRedis) -> None:
    wf = _create_workflow(client)
    body = client.post(
        f"/workflows/{wf['id']}/run", json={"input": {}, "run_config": {"max_concurrency": 8}}
    ).json()
    assert body["run_config"]["max_concurrency"] == 8
    bad = client.post(f"/workflows/{wf['id']}/run", json={"input": {}, "run_config": {"max_concurrency": 64}})
    assert bad.status_code == 422


def test_admission_is_atomic_under_concurrency(monkeypatch) -> None:
    """Six concurrent requests for one remaining slot: exactly one is admitted."""
    import threading

    from app.db.models.workflow import Workflow, WorkflowVersion
    from app.db.postgres import SessionLocal
    from app.schemas.run import WorkflowRunCreate
    from app.services.exceptions import QueueFullError

    monkeypatch.setattr(
        run_service, "get_settings",
        lambda: Settings(max_inflight_runs=100_000, max_active_runs_per_workflow=1),
    )
    with SessionLocal() as db:
        wf = Workflow(name="admission-race")
        db.add(wf)
        db.flush()
        v = WorkflowVersion(workflow_id=wf.id, version_number=1, graph_json={"nodes": [], "edges": []})
        db.add(v)
        db.flush()
        wf.current_version_id = v.id
        db.commit()
        wf_id = wf.id

    results: list[str] = []
    barrier = threading.Barrier(6)

    def attempt() -> None:
        with SessionLocal() as db:
            barrier.wait()
            try:
                run_service.create_run(db, FakeRedis(), wf_id, WorkflowRunCreate(input={}))
                results.append("admitted")
            except QueueFullError:
                db.rollback()
                results.append("refused")

    try:
        threads = [threading.Thread(target=attempt) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == ["admitted"] + ["refused"] * 5
    finally:
        with SessionLocal() as db:
            db.delete(db.get(Workflow, wf_id))
            db.commit()


def test_ops_queue_reports_saturation(client: TestClient, fake_redis: FakeRedis, small_capacity, monkeypatch,
                                     db_session: Session) -> None:
    from app.services import ops_service

    monkeypatch.setattr(ops_service, "get_settings", lambda: Settings(max_inflight_runs=2))
    wf = _create_workflow(client)
    client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    assert client.get("/ops/queue").status_code == 403  # global data: admins only (A-SEC-6)
    _, admin = make_user(db_session, "ops-admin@example.com", role="admin")
    body = client.get("/ops/queue", headers={"Authorization": f"Bearer {admin}"}).json()
    assert body["runs"]["queued"] >= 1
    assert body["capacity"]["max_inflight_runs"] == 2
    assert body["capacity"]["saturation"] >= 0.5
    assert body["stream"] is None  # the fake has no XINFO; reported, not crashed


def test_replay_of_dead_lettered_run_is_admitted(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    """Dead-letter replay: a dead-lettered run is immutable; replay creates a new,
    linked run with the same version and input, dispatched normally."""
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {"q": 1}}).json()["id"]
    run = db_session.get(WorkflowRun, uuid.UUID(run_id))
    run.status, run.termination_reason = "dead_lettered", "dead_lettered"
    db_session.commit()
    fake_redis.streams.clear()
    resp = client.post(f"/runs/{run_id}/replay")
    assert resp.status_code == 201, resp.text
    new = resp.json()
    assert new["id"] != run_id and new["status"] == "queued"
    assert db_session.get(WorkflowRun, uuid.UUID(new["id"])).input_json == {"q": 1}
    assert fake_redis.jobs()[0]["run_id"] == new["id"]
    assert db_session.get(WorkflowRun, uuid.UUID(run_id)).status == "dead_lettered"  # untouched
