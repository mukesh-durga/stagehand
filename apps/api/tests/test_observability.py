"""API metrics (bounded cardinality, access control), ops overview, trace ordering."""

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.api.routes import ops as ops_routes
from app.config import Settings
from app.schemas.trace import TraceEventResponse
from app.services.trace_service import order_and_dedupe

from .conftest import FakeRedis, make_user
from .test_runs import _create_workflow


def test_metrics_use_route_templates_not_ids(client: TestClient, fake_redis: FakeRedis) -> None:
    rid = uuid.uuid4()
    client.get(f"/runs/{rid}")  # 404, still counted
    body = client.get("/metrics").text
    assert 'route="/runs/{run_id}"' in body
    assert str(rid) not in body
    assert "stagehand_api_request_duration_seconds_bucket" in body


def test_metrics_access_policy(anon_client: TestClient, monkeypatch, db_session) -> None:
    monkeypatch.setattr(ops_routes, "get_settings", lambda: Settings(app_env="production", jwt_secret_key="x" * 40))
    assert anon_client.get("/metrics").status_code == 401  # production, no scrape token: admins only
    _, user = make_user(db_session, "plain@example.com")
    _, admin = make_user(db_session, "admin@example.com", role="admin")
    assert anon_client.get("/metrics", headers={"Authorization": f"Bearer {user}"}).status_code == 401
    assert anon_client.get("/metrics", headers={"Authorization": f"Bearer {admin}"}).status_code == 200
    monkeypatch.setattr(ops_routes, "get_settings", lambda: Settings(metrics_token="scrape-secret"))
    assert anon_client.get("/metrics").status_code == 401
    ok = anon_client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
    assert ok.status_code == 200 and "stagehand_runs" in ok.text


def test_overview_is_scoped_to_the_caller(client: TestClient, fake_redis: FakeRedis, db_session) -> None:
    wf = _create_workflow(client)
    for _ in range(3):
        client.post(f"/workflows/{wf['id']}/run", json={"input": {}})
    mine = client.get("/ops/overview").json()
    assert mine["runs"]["total"] == 3 and mine["runs"]["active"] == 3
    assert {"queue", "workers", "trend", "providers", "routing"} <= set(mine)
    assert mine["queue"] is None and mine["workers"] is None  # global load: admins only (A-SEC-6)
    _, admin = make_user(db_session, "admin@example.com", role="admin")
    as_admin = client.get("/ops/overview", headers={"Authorization": f"Bearer {admin}"}).json()
    assert as_admin["queue"]["runs"]["queued"] >= 3 and as_admin["runs"]["total"] == 0
    _, token = make_user(db_session, "other@example.com")
    theirs = client.get("/ops/overview", headers={"Authorization": f"Bearer {token}"}).json()
    assert theirs["runs"]["total"] == 0


def _ev(eid: str, ts: datetime, seq: int) -> TraceEventResponse:
    return TraceEventResponse(
        event_id=eid, run_id="r", workflow_id="w", workflow_version_id="v", node_id="",
        event_type="node_started", status="running", timestamp=ts, latency_ms=0, model_name="",
        input_tokens=0, output_tokens=0, estimated_cost_usd=0.0, tool_name="", retry_count=0,
        error_message="", metadata_json={"seq": seq},
    )


def test_trace_order_uses_seq_for_same_millisecond_and_dedupes() -> None:
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    events = [_ev("c", t, 3), _ev("a", t, 1), _ev("b", t, 2), _ev("a", t, 1)]
    assert [e.event_id for e in order_and_dedupe(events)] == ["a", "b", "c"]
