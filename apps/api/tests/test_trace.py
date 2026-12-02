"""Tests for GET /runs/{run_id}/trace (Milestone 7)."""

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_trace_store
from app.db.clickhouse import TRACE_COLUMNS
from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow, WorkflowVersion
from app.main import app


class FakeTraceStore:
    """A TraceStore that returns canned rows (TRACE_COLUMNS order)."""

    def __init__(self, rows: list[tuple[Any, ...]]):
        self.rows = rows

    def ensure_ready(self) -> None:
        pass

    def get_events_by_run_id(self, run_id: Any) -> list[tuple[Any, ...]]:
        return self.rows

    def insert_event(self, event: Any) -> None:
        pass

    def insert_events(self, events: list[Any]) -> None:
        pass


def _use_clickhouse(rows: list[tuple[Any, ...]]) -> FakeTraceStore:
    fake = FakeTraceStore(rows)
    app.dependency_overrides[get_trace_store] = lambda: fake
    return fake


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_trace_store, None)


def _trace_row(event_type: str, ts: datetime, node_id: str = "") -> tuple[Any, ...]:
    values = {
        "event_id": str(uuid.uuid4()),
        "run_id": "00000000-0000-0000-0000-000000000000",
        "workflow_id": "wf",
        "workflow_version_id": "ver",
        "node_id": node_id,
        "event_type": event_type,
        "status": "running",
        "timestamp": ts,
        "latency_ms": 1,
        "model_name": "",
        "input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0.0,
        "tool_name": "",
        "retry_count": 0,
        "error_message": "",
        "metadata_json": "{}",
    }
    return tuple(values[c] for c in TRACE_COLUMNS)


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
        workflow_id=wf.id, workflow_version_id=version.id, status="completed", input_json={}
    )
    db_session.add(run)
    db_session.flush()
    return run


def test_trace_returns_events_ordered(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    t1 = datetime(2026, 6, 18, 0, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 18, 0, 0, 1, tzinfo=timezone.utc)
    _use_clickhouse(
        [
            _trace_row("run_started", t1),
            _trace_row("run_completed", t2),
        ]
    )

    resp = client.get(f"/runs/{run.id}/trace")
    assert resp.status_code == 200
    events = resp.json()
    assert [e["event_type"] for e in events] == ["run_started", "run_completed"]
    assert events[0]["timestamp"] < events[1]["timestamp"]


def test_trace_empty_for_existing_run(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_clickhouse([])
    resp = client.get(f"/runs/{run.id}/trace")
    assert resp.status_code == 200
    assert resp.json() == []


def test_trace_missing_run_returns_404(client: TestClient) -> None:
    _use_clickhouse([])
    resp = client.get(f"/runs/{uuid.uuid4()}/trace")
    assert resp.status_code == 404


# --- Phase 20: tenants see allowlisted trace metadata only ------------------------------


def _row_with_meta(meta: dict) -> tuple[Any, ...]:
    import json

    row = list(_trace_row("run_recovered", datetime(2026, 6, 18, tzinfo=timezone.utc)))
    row[TRACE_COLUMNS.index("metadata_json")] = json.dumps(meta)
    return tuple(row)


META = {"seq": 3, "attempt": 2, "fencing_token": 7, "worker_id": "build-host-17:4242:ab12cd34",
        "completed_by": "build-host-17:4242:ab12cd34", "token": "[REDACTED]", "debug_internal": {"x": 1}}


def test_owner_sees_only_allowlisted_trace_metadata(client: TestClient, db_session) -> None:
    run = _make_run(db_session)
    _use_clickhouse([_row_with_meta(META)])
    meta = client.get(f"/runs/{run.id}/trace").json()[0]["metadata_json"]
    assert meta == {"seq": 3, "attempt": 2, "fencing_token": 7,
                    "worker_id": "ab12cd34", "completed_by": "ab12cd34"}  # host and pid removed


def test_admin_sees_full_trace_metadata_for_their_own_runs(anon_client: TestClient, db_session) -> None:
    from .conftest import make_user

    admin, token = make_user(db_session, "admin-trace@example.com", role="admin")
    db_session.info["test_user_id"] = admin.id
    run = _make_run(db_session)
    _use_clickhouse([_row_with_meta(META)])
    resp = anon_client.get(f"/runs/{run.id}/trace", headers={"Authorization": f"Bearer {token}"})
    assert resp.json()[0]["metadata_json"] == META


def test_admins_cannot_read_other_tenants_traces(anon_client: TestClient, db_session, test_user) -> None:
    """The admin role is for platform operations, not a tenant-data superuser."""
    from .conftest import make_user

    run = _make_run(db_session)  # owned by test_user
    _use_clickhouse([_row_with_meta(META)])
    _, admin = make_user(db_session, "admin-other@example.com", role="admin")
    assert anon_client.get(f"/runs/{run.id}/trace",
                           headers={"Authorization": f"Bearer {admin}"}).status_code == 404


def test_api_trace_allowlist_matches_the_shared_spec() -> None:
    import json
    from pathlib import Path

    from app.core import trace_fields

    spec = json.loads((Path(__file__).resolve().parents[3] / "infra" / "trace_fields.json").read_text())
    assert trace_fields.OWNER_VISIBLE == frozenset(spec["owner_visible"])
    assert trace_fields.OPAQUE_ID == frozenset(spec["opaque_id"])
    assert not (set(spec["internal"]) & (trace_fields.OWNER_VISIBLE | trace_fields.OPAQUE_ID))


def test_checkpoint_worker_ids_hide_host_and_pid_from_owners(client: TestClient, db_session) -> None:
    from app.db.models.run import NodeExecution

    run = _make_run(db_session)
    wid = "build-host-17:4242:ab12cd34"
    db_session.add(NodeExecution(run_id=run.id, workflow_version_id=run.workflow_version_id, node_id="n",
                                 node_type="tool", invocation_id="x", status="completed", worker_id=wid,
                                 attempts_json=[{"worker_id": wid, "fencing_token": 1}], depends_on=[],
                                 checkpoint_json={}))
    db_session.flush()
    node = client.get(f"/runs/{run.id}/nodes").json()[0]
    assert node["worker_id"] == "ab12cd34" and node["attempts"][0]["worker_id"] == "ab12cd34"
    assert "build-host" not in str(node)


def test_trace_pages_are_windows_of_the_ordered_trace(client: TestClient, db_session) -> None:
    """Phase 22: long traces are read page by page; every page reports the total."""
    from datetime import timedelta

    run = _make_run(db_session)
    t0 = datetime(2026, 12, 2, tzinfo=timezone.utc)
    rows = [_trace_row("node_started", t0 + timedelta(milliseconds=i), f"n{i}") for i in range(7)]
    _use_clickhouse(list(reversed(rows)))  # stored out of order
    pages, offset = [], 0
    while True:
        resp = client.get(f"/runs/{run.id}/trace?offset={offset}&limit=3")
        assert resp.status_code == 200 and resp.headers["X-Trace-Total"] == "7"
        body = resp.json()
        if not body:
            break
        assert ("X-Trace-Truncated" in resp.headers) == (offset + 3 < 7)
        pages.append([e["node_id"] for e in body])
        offset += len(body)
    assert pages == [["n0", "n1", "n2"], ["n3", "n4", "n5"], ["n6"]]
    assert client.get(f"/runs/{run.id}/trace?offset=-1").status_code == 422


def test_trace_timestamps_are_written_and_returned_as_utc() -> None:
    """A-P28-1: naive datetimes were converted by clickhouse_connect with the
    host's local timezone (stored +5 h on a US-Eastern host), and naive
    timestamps were returned without an offset, so browsers read them as local
    time. Writes are aware UTC now, and responses carry the offset."""
    from datetime import datetime, timedelta, timezone

    from app.db.trace_store import ClickHouseTraceStore, TraceRecord
    from app.services.trace_service import _row_to_response

    eastern = timezone(timedelta(hours=-5))
    rec = TraceRecord(event_id="e", run_id="r", workflow_id="w", workflow_version_id="v", event_type="run_started",
                      status="running", timestamp=datetime(2026, 12, 2, 9, 0, tzinfo=eastern))
    written = ClickHouseTraceStore(client=None)._row(rec)[7]
    assert written == datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc) and written.tzinfo is timezone.utc

    row = ("e", "r", "w", "v", "", "run_started", "running", datetime(2026, 12, 2, 14, 0), 0, "", 0, 0, 0.0, "", 0,
           "", "{}")
    body = _row_to_response(row).model_dump(mode="json")
    assert body["timestamp"].endswith("Z") or body["timestamp"].endswith("+00:00")
