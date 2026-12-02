"""Tests for WS /ws/runs/{run_id} live trace streaming."""

import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow, WorkflowVersion
from app.db.redis import get_async_redis
from app.main import app


class FakeAsyncRedis:
    """Minimal async Redis stub backed by an in-memory list."""

    def __init__(self, items: list[str]):
        self.items = items

    async def llen(self, key: str) -> int:
        return len(self.items)

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        return self.items[start : end + 1]


def _use_redis(items: list[str]) -> None:
    app.dependency_overrides[get_async_redis] = lambda: FakeAsyncRedis(items)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_async_redis, None)


def _make_run(db_session) -> WorkflowRun:
    wf = Workflow(name="t", owner_id=db_session.info.get("test_user_id"))
    db_session.add(wf)
    db_session.flush()
    version = WorkflowVersion(
        workflow_id=wf.id, version_number=1, graph_json={"nodes": [], "edges": []}
    )
    db_session.add(version)
    db_session.flush()
    run = WorkflowRun(
        workflow_id=wf.id, workflow_version_id=version.id, status="queued", input_json={}
    )
    db_session.add(run)
    db_session.flush()
    return run


def _event(run_id, event_type: str, node_id: str = "") -> str:
    return json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "run_id": str(run_id),
            "workflow_id": "wf",
            "workflow_version_id": "ver",
            "node_id": node_id,
            "event_type": event_type,
            "status": "running",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "latency_ms": 0,
            "model_name": "",
            "input_tokens": 0,
            "output_tokens": 0,
            "estimated_cost_usd": 0.0,
            "tool_name": "",
            "retry_count": 0,
            "error_message": "",
            "metadata_json": {},
        }
    )


def test_ws_connects_and_streams_events(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_redis(
        [
            _event(run.id, "run_started"),
            _event(run.id, "node_started", "n1"),
            _event(run.id, "node_completed", "n1"),
            _event(run.id, "run_completed"),
        ]
    )

    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as websocket:
        assert websocket.receive_json()["type"] == "connected"
        assert websocket.receive_json()["event_type"] == "run_started"
        assert websocket.receive_json()["event_type"] == "node_started"
        assert websocket.receive_json()["event_type"] == "node_completed"
        assert websocket.receive_json()["event_type"] == "run_completed"
        # Server closes after the terminal event.
        with pytest.raises(WebSocketDisconnect):
            websocket.receive_json()


def _bearer(client: TestClient) -> list[str]:
    return ["bearer", client.headers["Authorization"].split(" ", 1)[1]]


def test_ws_missing_run_is_rejected(client: TestClient) -> None:
    _use_redis([])
    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect(f"/ws/runs/{uuid.uuid4()}", subprotocols=_bearer(client)):
            pass
    assert ei.value.code == 4404


def test_ws_requires_token(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_redis([])
    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect(f"/ws/runs/{run.id}"):
            pass
    assert ei.value.code == 4401


def test_ws_reconnect_resumes_after_offset(client: TestClient, db_session) -> None:
    """A reconnecting client passes ?after=<n> and receives only new events."""
    run = _make_run(db_session)
    _use_redis([
        _event(run.id, "run_started"),
        _event(run.id, "node_started", "n1"),
        _event(run.id, "node_completed", "n1"),
        _event(run.id, "run_completed"),
    ])
    with client.websocket_connect(f"/ws/runs/{run.id}?after=2", subprotocols=_bearer(client)) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected" and hello["after"] == 2
        assert ws.receive_json()["event_type"] == "node_completed"
        assert ws.receive_json()["event_type"] == "run_completed"


class _RecordingRedis(FakeAsyncRedis):
    """Records whether the request's DB session holds a transaction while streaming."""

    def __init__(self, items: list[str], db_session):
        super().__init__(items)
        self.db_session = db_session
        self.in_tx: list[bool] = []

    async def llen(self, key: str) -> int:
        self.in_tx.append(self.db_session.in_transaction())
        return await super().llen(key)


def test_ws_does_not_hold_db_transaction_while_streaming(client: TestClient, db_session) -> None:
    """Audit A-API-1: an open socket must not pin a pooled DB connection.

    Before the fix the authorization query left the session idle-in-transaction
    for the socket's lifetime; pool_size + max_overflow open sockets starved
    every REST request.
    """
    run = _make_run(db_session)
    fake = _RecordingRedis([_event(run.id, "run_started"), _event(run.id, "run_completed")], db_session)
    app.dependency_overrides[get_async_redis] = lambda: fake
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        assert ws.receive_json()["type"] == "connected"
        assert ws.receive_json()["event_type"] == "run_started"
        assert ws.receive_json()["event_type"] == "run_completed"
    assert fake.in_tx and not any(fake.in_tx)


def test_ws_ends_for_finished_run_without_live_events(client: TestClient, db_session, monkeypatch) -> None:
    """Audit A-API-2: expired/missing live list for a finished run used to poll forever."""
    from app.api.routes import ws as ws_route

    monkeypatch.setattr(ws_route, "_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(ws_route, "_STATUS_CHECK_EVERY", 1)
    run = _make_run(db_session)
    run.status = "completed"
    db_session.flush()
    _use_redis([])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        assert ws.receive_json()["type"] == "connected"
        end = ws.receive_json()
        assert end["type"] == "end" and end["status"] == "completed"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_ws_closes_an_open_stream_when_its_session_is_revoked(client: TestClient, db_session, monkeypatch) -> None:
    """Phase 20: a stream may outlive its access token but not its session."""
    import jwt as pyjwt

    from app.api.routes import ws as ws_routes
    from app.db.models.user import AuthSession

    monkeypatch.setattr(ws_routes, "SESSION_RECHECK_SECONDS", 0.05)
    run = _make_run(db_session)
    _use_redis([_event(run.id, "run_started")])  # still running: the stream stays open
    sid = pyjwt.decode(_bearer(client)[1], options={"verify_signature": False})["sid"]
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as websocket:
        assert websocket.receive_json()["type"] == "connected"
        assert websocket.receive_json()["event_type"] == "run_started"
        session = db_session.get(AuthSession, uuid.UUID(sid))
        session.revoked_at = datetime.now(timezone.utc)
        db_session.flush()
        end = websocket.receive_json()
        assert end["type"] == "end" and end["reason"] == "session ended"
        with pytest.raises(WebSocketDisconnect) as ei:
            websocket.receive_json()
        assert ei.value.code == 4401


def test_ws_events_carry_only_allowlisted_metadata(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    ev = json.loads(_event(run.id, "run_completed"))
    ev["metadata_json"] = {"seq": 1, "worker_id": "host:1:abc", "internal_debug": "x"}
    _use_redis([json.dumps(ev)])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as websocket:
        websocket.receive_json()
        assert websocket.receive_json()["metadata_json"] == {"seq": 1, "worker_id": "abc"}


# --- Phase 22: delivery contract ---------------------------------------------------------


@pytest.fixture
def fast_polls(monkeypatch):
    from app.api.routes import ws as ws_route

    monkeypatch.setattr(ws_route, "_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(ws_route, "_STATUS_CHECK_EVERY", 1)


def test_ws_events_carry_their_list_offset(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_redis([_event(run.id, "run_started"), "not json", _event(run.id, "run_completed")])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        assert ws.receive_json()["stream_offset"] == 0
        assert ws.receive_json()["stream_offset"] == 2  # the unreadable item keeps its slot


def test_ws_reports_a_recreated_list_and_restarts_from_zero(client: TestClient, db_session) -> None:
    """The client held 3 events of a list that expired; the new list is longer
    but its element 2 is a different event: offsets no longer line up."""
    run = _make_run(db_session)
    items = [_event(run.id, "node_started", f"n{i}") for i in range(5)]
    _use_redis(items)
    with client.websocket_connect(f"/ws/runs/{run.id}?after=3&last_event_id=not-the-same",
                                  subprotocols=_bearer(client)) as ws:
        assert ws.receive_json()["type"] == "connected"
        assert ws.receive_json()["type"] == "stream_reset"
        replayed = [ws.receive_json() for _ in range(5)]
        assert [e["stream_offset"] for e in replayed] == [0, 1, 2, 3, 4]


def test_ws_reconnect_with_matching_last_event_is_not_reset(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    items = [_event(run.id, "run_started"), _event(run.id, "node_started", "n1"), _event(run.id, "run_completed")]
    _use_redis(items)
    last = json.loads(items[1])["event_id"]
    with client.websocket_connect(f"/ws/runs/{run.id}?after=2&last_event_id={last}",
                                  subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        nxt = ws.receive_json()
        assert nxt["event_type"] == "run_completed" and nxt["stream_offset"] == 2


def test_ws_reports_a_shorter_list_as_reset(client: TestClient, db_session, fast_polls) -> None:
    run = _make_run(db_session)
    run.status = "running"
    db_session.flush()
    _use_redis([_event(run.id, "run_started")])  # the client already had 10
    with client.websocket_connect(f"/ws/runs/{run.id}?after=10", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        assert ws.receive_json()["type"] == "stream_reset"
        assert ws.receive_json()["event_type"] == "run_started"


def test_ws_pauses_for_reconciliation_instead_of_ending(client: TestClient, db_session) -> None:
    """Audit A-TR-4: needs_reconciliation is a pause; the client resumes later."""
    run = _make_run(db_session)
    run.status = "needs_reconciliation"
    db_session.flush()
    _use_redis([_event(run.id, "run_started"), _event(run.id, "run_needs_reconciliation")])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        ws.receive_json()
        assert ws.receive_json()["event_type"] == "run_needs_reconciliation"
        paused = ws.receive_json()
        assert paused == {"type": "paused", "run_id": str(run.id), "status": "needs_reconciliation",
                          "after": 2, "reason": "run paused for reconciliation"}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_ws_streams_past_an_old_pause_of_a_resumed_run(client: TestClient, db_session) -> None:
    """Before Phase 22 a fresh viewer of a resumed run stopped at the old pause."""
    run = _make_run(db_session)
    run.status = "completed"
    db_session.flush()
    _use_redis([
        _event(run.id, "run_started"),
        _event(run.id, "run_needs_reconciliation"),
        _event(run.id, "run_recovered"),
        _event(run.id, "run_completed"),
    ])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        types = [ws.receive_json()["event_type"] for _ in range(4)]
        assert types == ["run_started", "run_needs_reconciliation", "run_recovered", "run_completed"]


def test_ws_keeps_streaming_when_the_pause_was_already_resolved(client: TestClient, db_session, fast_polls) -> None:
    """The pause event is the newest listed, but the run is running again."""
    run = _make_run(db_session)
    run.status = "running"
    db_session.flush()
    items = [_event(run.id, "run_needs_reconciliation")]
    _use_redis(items)
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        assert ws.receive_json()["event_type"] == "run_needs_reconciliation"
        items.append(_event(run.id, "run_completed"))  # the resumed run finishes
        assert ws.receive_json()["event_type"] == "run_completed"


def test_ws_paused_run_without_live_events_reports_paused(client: TestClient, db_session, fast_polls) -> None:
    run = _make_run(db_session)
    run.status = "needs_reconciliation"
    db_session.flush()
    _use_redis([])
    with client.websocket_connect(f"/ws/runs/{run.id}", subprotocols=_bearer(client)) as ws:
        ws.receive_json()
        msg = ws.receive_json()
        assert msg["type"] == "paused" and msg["status"] == "needs_reconciliation"
