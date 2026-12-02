"""Tool catalog and reconciliation endpoints (runtime upgrade phase 3)."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models.run import WorkflowRun
from app.db.models.tool_receipt import ToolReceipt

from .conftest import FakeRedis
from .test_runs import _create_workflow


def _paused_run(client: TestClient, db: Session, *, required: bool = True) -> tuple[str, str]:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    run = db.get(WorkflowRun, uuid.UUID(run_id))
    run.status = "needs_reconciliation"
    run.termination_reason = "needs_reconciliation"
    rec = ToolReceipt(
        idempotency_key=f"stagehand:{run_id}:notify:0",
        run_id=run.id,
        node_id="notify",
        invocation_id=f"{run_id}:notify:0",
        tool_name="mock_send_notification",
        input_fingerprint="f" * 64,
        state="unknown" if required else "succeeded",
        attempts_json=[{"status": "started"}, {"status": "unknown"}],
        reconciliation_state="required" if required else "not_required",
        fencing_token=1,
    )
    db.add(rec)
    db.commit()
    return run_id, str(rec.id)


def test_tool_catalog_lists_safety_metadata(client: TestClient) -> None:
    tools = {t["name"]: t for t in client.get("/tools").json()}
    assert {"calculator", "mock_search", "mock_create_ticket", "mock_send_notification"} <= set(tools)
    assert tools["mock_create_ticket"]["idempotency"] == "transactional"
    assert tools["mock_send_notification"]["reconciliation"] == "manual"
    assert tools["calculator"]["side_effect"] is False
    assert "properties" in tools["mock_create_ticket"]["input_schema"]


def test_list_and_resolve_then_resume(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    run_id, rid = _paused_run(client, db_session)
    receipts = client.get(f"/runs/{run_id}/tool-receipts").json()
    assert receipts[0]["reconciliation_state"] == "required"

    # Resume is refused while a receipt is unresolved.
    assert client.post(f"/runs/{run_id}/resume").status_code == 409

    body = client.post(
        f"/runs/{run_id}/tool-receipts/{rid}/resolve",
        json={"outcome": "succeeded", "result": {"notification_id": "n-1", "recipient": "a@b.co"}, "note": "seen in provider log"},
    ).json()
    assert body["reconciliation_state"] == "resolved"
    assert body["state"] == "succeeded"
    assert body["result"]["notification_id"] == "n-1"
    assert body["attempts"][-1]["status"] == "resolved_succeeded"

    fake_redis.streams.clear()
    resumed = client.post(f"/runs/{run_id}/resume").json()
    assert resumed["status"] == "queued"
    assert resumed["dispatched_at"] is not None
    assert fake_redis.jobs()[0]["run_id"] == run_id


def test_resolve_failed_marks_receipt_failed(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    run_id, rid = _paused_run(client, db_session)
    body = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "failed"}).json()
    assert body["state"] == "failed" and body["resolution"] == "failed"


def test_resolve_rejects_non_required_and_bad_outcome(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    run_id, rid = _paused_run(client, db_session, required=False)
    assert client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "failed"}).status_code == 409
    assert client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "maybe"}).status_code == 422
    assert client.post(f"/runs/{run_id}/tool-receipts/{uuid.uuid4()}/resolve", json={"outcome": "failed"}).status_code == 404


def test_resume_requires_needs_reconciliation(client: TestClient, fake_redis: FakeRedis) -> None:
    wf = _create_workflow(client)
    run_id = client.post(f"/workflows/{wf['id']}/run", json={"input": {}}).json()["id"]
    assert client.post(f"/runs/{run_id}/resume").status_code == 409
    assert client.post(f"/runs/{uuid.uuid4()}/resume").status_code == 404


def test_resume_is_subject_to_admission(client: TestClient, fake_redis: FakeRedis, db_session: Session, monkeypatch) -> None:
    """Audit A-SEC-7: resuming re-enters the queue and must respect the caps."""
    from app.config import Settings
    from app.services import run_service

    run_id, rid = _paused_run(client, db_session)
    client.post(
        f"/runs/{run_id}/tool-receipts/{rid}/resolve",
        json={"outcome": "failed", "note": "provider log shows nothing"},
    )
    # Fill the global queue: one other run is active, capacity is 1.
    _create_and_run = client.post(f"/workflows/{_create_workflow(client)['id']}/run", json={"input": {}})
    assert _create_and_run.status_code == 201
    monkeypatch.setattr(run_service, "get_settings", lambda: Settings(max_inflight_runs=1))
    resp = client.post(f"/runs/{run_id}/resume")
    assert resp.status_code == 429
    assert resp.json()["detail"]["error"] == "queue_full"
    assert db_session.get(WorkflowRun, uuid.UUID(run_id)).status == "needs_reconciliation"


def test_resolve_requires_paused_run(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    """Audit A-TL-5: while a worker owns the run an attempt may be in flight."""
    run_id, rid = _paused_run(client, db_session)
    db_session.get(WorkflowRun, uuid.UUID(run_id)).status = "running"
    db_session.commit()
    resp = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "failed"})
    assert resp.status_code == 409 and "paused" in resp.json()["detail"]


def test_resume_clears_an_old_cancel_request(client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    """Audit A-DX-7: a cancel requested before the pause cancelled the resumed run at once."""
    from datetime import datetime, timezone

    run_id, rid = _paused_run(client, db_session)
    db_session.get(WorkflowRun, uuid.UUID(run_id)).cancel_requested_at = datetime.now(timezone.utc)
    db_session.commit()
    client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "failed"})
    assert client.post(f"/runs/{run_id}/resume").status_code == 200
    db_session.expire_all()
    assert db_session.get(WorkflowRun, uuid.UUID(run_id)).cancel_requested_at is None


def test_receipt_worker_ids_hide_host_and_pid_from_owners(client: TestClient, db_session: Session) -> None:
    """Phase 22 (found in e2e): receipts listed raw worker ids (host:pid:suffix)
    although the trace and checkpoint APIs already reduced them for owners."""
    run_id, rid = _paused_run(client, db_session)
    rec = db_session.get(ToolReceipt, uuid.UUID(rid))
    rec.attempts_json = [{"status": "started", "worker_id": "build-host-7:4242:ab12cd"},
                         {"status": "unknown", "worker_id": "build-host-7:4242:ab12cd"}]
    db_session.commit()
    listed = client.get(f"/runs/{run_id}/tool-receipts").json()[0]["attempts"]
    assert [a["worker_id"] for a in listed] == ["ab12cd", "ab12cd"]
    resolved = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve",
                           json={"outcome": "failed", "note": "not delivered"}).json()
    assert "build-host-7" not in str(resolved["attempts"])


def test_succeeded_resolution_needs_a_result_the_tool_could_return(client: TestClient, db_session: Session) -> None:
    """Phase 23 (found by the browser test): "It happened" without a result was
    stored as {"resolved_by_operator": true}; the resumed run then failed output
    validation. The API now refuses such a resolution and says what is missing."""
    run_id, rid = _paused_run(client, db_session)
    bad = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve", json={"outcome": "succeeded"})
    assert bad.status_code == 422
    assert "notification_id" in bad.json()["detail"] and "recipient" in bad.json()["detail"]
    wrong_type = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve",
                             json={"outcome": "succeeded", "result": {"notification_id": 7, "recipient": "a@b.co"}})
    assert wrong_type.status_code == 422
    assert client.get(f"/runs/{run_id}/tool-receipts").json()[0]["reconciliation_state"] == "required"
    ok = client.post(f"/runs/{run_id}/tool-receipts/{rid}/resolve",
                     json={"outcome": "succeeded", "result": {"notification_id": "n-9", "recipient": "a@b.co"}})
    assert ok.status_code == 200 and ok.json()["result"] == {"notification_id": "n-9", "recipient": "a@b.co"}
