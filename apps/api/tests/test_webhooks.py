"""Inbound webhooks (Phase 25): signed deliveries start runs, exactly once per event."""

from __future__ import annotations

import json
import time
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models.run import WorkflowRun
from app.db.models.webhook import WebhookDelivery
from app.services import run_service, webhook_service

from .conftest import FakeRedis, make_user
from .test_runs import _create_workflow


def _enable(client: TestClient) -> tuple[str, dict]:
    wf = _create_workflow(client)
    resp = client.post(f"/workflows/{wf['id']}/webhook")
    assert resp.status_code == 200, resp.text
    return wf["id"], resp.json()


def _deliver(client: TestClient, hook: dict, payload, *, event_id: str = "evt-1", secret: str | None = None,
             ts: int | None = None, raw: bytes | None = None):
    body = raw if raw is not None else json.dumps(payload).encode()
    stamp = str(ts if ts is not None else int(time.time()))
    headers = {"Content-Type": "application/json", "X-Stagehand-Event-Id": event_id,
               "X-Stagehand-Timestamp": stamp,
               "X-Stagehand-Signature": webhook_service.sign(secret or hook["secret"], stamp, body)}
    client.headers.pop("Authorization", None)  # the signature is the only credential
    return client.post(hook["url_path"], content=body, headers=headers)


def _runs(db: Session, workflow_id: str) -> int:
    return db.scalar(select(func.count()).select_from(WorkflowRun)
                     .where(WorkflowRun.workflow_id == uuid.UUID(workflow_id)))


def test_owner_enables_a_webhook_and_sees_the_secret_once(client: TestClient) -> None:
    wf_id, hook = _enable(client)
    assert hook["secret"].startswith("whsec_") and hook["url_path"].startswith("/hooks/")
    shown = client.get(f"/workflows/{wf_id}/webhook").json()
    assert shown == {"enabled": True, "url_path": hook["url_path"], "secret": None, "rotated": False}


def test_other_users_cannot_manage_the_webhook(client: TestClient, db_session: Session) -> None:
    wf_id, _ = _enable(client)
    _, other_token = make_user(db_session, "other@example.com")
    client.headers["Authorization"] = f"Bearer {other_token}"
    assert client.get(f"/workflows/{wf_id}/webhook").status_code == 404
    assert client.post(f"/workflows/{wf_id}/webhook").status_code == 404


def test_signed_delivery_starts_one_run_and_redelivery_returns_it(
        client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    wf_id, hook = _enable(client)
    first = _deliver(client, hook, {"ticket": {"subject": "VPN down"}})
    assert first.status_code == 202, first.text
    again = _deliver(client, hook, {"ticket": {"subject": "VPN down"}})
    assert again.status_code == 200
    assert again.json() == {"run_id": first.json()["run_id"], "duplicate": True}
    assert _runs(db_session, wf_id) == 1 and len(fake_redis.jobs()) == 1
    run = db_session.get(WorkflowRun, uuid.UUID(first.json()["run_id"]))
    assert run.input_json == {"ticket": {"subject": "VPN down"}} and run.status == "queued"
    # A different event id is a different event.
    assert _deliver(client, hook, {"x": 1}, event_id="evt-2").status_code == 202
    assert _runs(db_session, wf_id) == 2


def test_forged_stale_or_unknown_deliveries_are_refused_alike(
        client: TestClient, fake_redis: FakeRedis, db_session: Session) -> None:
    wf_id, hook = _enable(client)
    bad = [
        _deliver(client, hook, {"a": 1}, secret="whsec_wrong"),
        _deliver(client, hook, {"a": 1}, ts=int(time.time()) - 3600),  # replayed an hour later
        _deliver(client, hook, {"a": 1}, event_id=""),
        _deliver(client, {**hook, "url_path": f"/hooks/{uuid.uuid4()}"}, {"a": 1}),
        _deliver(client, {**hook, "url_path": "/hooks/not-a-uuid"}, {"a": 1}),
    ]
    assert [r.status_code for r in bad] == [401] * 5
    assert len({r.text for r in bad}) == 1  # no oracle: identical answers
    # A body changed after signing fails too.
    body = json.dumps({"a": 1}).encode()
    stamp = str(int(time.time()))
    resp = client.post(hook["url_path"], content=b'{"a": 2}', headers={
        "X-Stagehand-Event-Id": "e", "X-Stagehand-Timestamp": stamp,
        "X-Stagehand-Signature": webhook_service.sign(hook["secret"], stamp, body)})
    assert resp.status_code == 401
    assert _runs(db_session, wf_id) == 0 and fake_redis.jobs() == []


def test_rotation_invalidates_the_old_secret(client: TestClient, fake_redis: FakeRedis) -> None:
    wf_id, old = _enable(client)
    rotated = client.post(f"/workflows/{wf_id}/webhook").json()
    assert rotated["rotated"] and rotated["secret"] != old["secret"] and rotated["url_path"] == old["url_path"]
    assert _deliver(client, old, {"a": 1}).status_code == 401
    assert _deliver(client, rotated, {"a": 1}).status_code == 202


def test_payload_must_be_a_bounded_json_object(client: TestClient, fake_redis: FakeRedis, monkeypatch) -> None:
    _, hook = _enable(client)
    assert _deliver(client, hook, None, raw=b"[1, 2]").status_code == 400
    assert _deliver(client, hook, None, raw=b"not json", event_id="e2").status_code == 400
    big = json.dumps({"blob": "x" * 70_000}).encode()
    assert _deliver(client, hook, None, raw=big, event_id="e3").status_code == 413


def test_a_full_queue_answers_429_and_the_retry_succeeds(
        client: TestClient, fake_redis: FakeRedis, db_session: Session, monkeypatch) -> None:
    wf_id, hook = _enable(client)
    monkeypatch.setattr(run_service, "get_settings", lambda: Settings(max_inflight_runs=0))
    full = _deliver(client, hook, {"a": 1})
    assert full.status_code == 429 and full.headers.get("Retry-After")
    assert db_session.scalar(select(func.count()).select_from(WebhookDelivery)) == 0  # not consumed
    monkeypatch.undo()
    assert _deliver(client, hook, {"a": 1}).status_code == 202


def test_deleting_the_webhook_stops_deliveries(client: TestClient, fake_redis: FakeRedis) -> None:
    wf_id, hook = _enable(client)
    assert client.delete(f"/workflows/{wf_id}/webhook").status_code == 204
    assert _deliver(client, hook, {"a": 1}).status_code == 401


def test_production_without_a_signing_key_disables_webhooks(client: TestClient, monkeypatch) -> None:
    wf = _create_workflow(client)
    monkeypatch.setattr(webhook_service, "get_settings",
                        lambda: Settings(app_env="production", jwt_secret_key="k" * 40))
    resp = client.post(f"/workflows/{wf['id']}/webhook")
    assert resp.status_code == 503 and resp.json()["detail"]["error"] == "webhooks_disabled"
