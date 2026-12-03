"""Phase 59: run history merges ClickHouse rows with events still held in
``trace_event_spill`` (ClickHouse refused them), unique by event_id, in time order."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db.models.trace import TraceEventSpill
from app.db.trace_store import ClickHouseTraceStore, dedupe_rows

T0 = datetime(2026, 12, 3, 5, 29, tzinfo=timezone.utc)


def _row(event_id: str, run_id: str, offset_s: int, event_type: str) -> tuple[Any, ...]:
    # ClickHouse returns naive UTC datetimes.
    ts = (T0 + timedelta(seconds=offset_s)).replace(tzinfo=None)
    return (event_id, run_id, str(uuid.uuid4()), str(uuid.uuid4()), "n", event_type, "ok", ts,
            0, "", 0, 0, 0.0, "", 0, "", "{}")


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.result_rows = rows


class FakeClickHouse:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def query(self, _sql: str, parameters: dict[str, Any]) -> FakeResult:
        return FakeResult([r for r in self.rows if r[1] == parameters["run_id"]])


def test_history_includes_spilled_events_once_and_in_order(db_session) -> None:
    run_id = uuid.uuid4()
    rid = str(run_id)
    ch_rows = [_row("e1", rid, 0, "run_started"), _row("e4", rid, 30, "run_completed")]
    # e2/e3 were spilled during the outage; e4 was drained to ClickHouse but its
    # spill row was not deleted yet (a crash between insert and delete).
    for eid, off, et in (("e2", 10, "node_started"), ("e3", 20, "node_completed"), ("e4", 30, "run_completed")):
        db_session.add(TraceEventSpill(
            event_id=eid, run_id=run_id, workflow_id=uuid.uuid4(), workflow_version_id=uuid.uuid4(),
            node_id="n", event_type=et, status="ok", timestamp=T0 + timedelta(seconds=off),
            metadata_json={"spilled": True},
        ))
    db_session.flush()

    rows = ClickHouseTraceStore(FakeClickHouse(ch_rows), db_session).get_events_by_run_id(rid)
    assert [r[0] for r in rows] == ["e1", "e2", "e3", "e4"]
    assert json.loads(rows[1][16]) == {"spilled": True}


def test_store_without_session_reads_clickhouse_only() -> None:
    rid = str(uuid.uuid4())
    rows = ClickHouseTraceStore(FakeClickHouse([_row("a", rid, 0, "run_started")])).get_events_by_run_id(rid)
    assert [r[0] for r in rows] == ["a"]


def test_dedupe_rows_handles_naive_and_aware_timestamps() -> None:
    rid = str(uuid.uuid4())
    naive = _row("x", rid, 5, "node_started")
    aware = (*_row("y", rid, 1, "run_started")[:7], T0 + timedelta(seconds=1), *naive[8:])
    assert [r[0] for r in dedupe_rows([naive, aware, naive])] == ["y", "x"]
