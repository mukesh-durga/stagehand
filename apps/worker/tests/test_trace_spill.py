"""Phase 59: a ClickHouse outage must not lose trace history.

Fault injection uses fake sinks/clients (no ClickHouse restart); the spill and
drain paths run against the real Postgres test database inside a rolled-back
transaction-free scope (rows are cleaned up explicitly).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import text

from worker.db import engine
from worker.engine.trace import TraceEvent
from worker.engine.trace_sinks import (
    BatchingWriter,
    ClickHouseSink,
    LazyClickHouseClient,
    PostgresSink,
    SinkUnavailable,
    SpillDrainer,
)


def _ev(i: int, run_id: str | None = None, event_type: str = "node_started") -> TraceEvent:
    return TraceEvent(
        event_id=uuid.uuid4().hex, run_id=run_id or str(uuid.uuid4()), workflow_id=str(uuid.uuid4()),
        workflow_version_id=str(uuid.uuid4()), node_id=f"n{i}", event_type=event_type, status="ok",
        timestamp=datetime(2026, 12, 3, tzinfo=timezone.utc) + timedelta(milliseconds=i),
        metadata_json={"i": i},
    )


class FakeSink:
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name = name
        self.fail = fail
        self.got: list[TraceEvent] = []
        self.calls = 0

    def write(self, events: list[TraceEvent]) -> None:
        self.calls += 1
        if self.fail:
            raise ConnectionError(f"{self.name} down")
        self.got.extend(events)


def _writer(primary: Any, spill: Any = None, **kw: Any) -> BatchingWriter:
    return BatchingWriter([primary], max_batch=1000, flush_interval_s=0, spill=spill, **kw)


def test_failed_primary_batch_is_spilled_not_dropped() -> None:
    ch, spill = FakeSink("clickhouse", fail=True), FakeSink("spill")
    w = _writer(ch, spill)
    events = [_ev(i) for i in range(3)]
    for e in events:
        w.add(e)
    w.flush()
    assert [e.event_id for e in spill.got] == [e.event_id for e in events]
    assert w.spilled == 3 and w.dropped == 0 and w.pending_retry() == 0


def test_when_spill_also_fails_events_wait_and_are_delivered_in_order() -> None:
    ch, spill = FakeSink("clickhouse", fail=True), FakeSink("spill", fail=True)
    w = _writer(ch, spill)
    first = [_ev(i) for i in range(2)]
    for e in first:
        w.add(e)
    w.flush()
    assert w.pending_retry() == 2 and not ch.got
    ch.fail = False
    later = _ev(9)
    w.add(later)
    w.flush()
    assert [e.event_id for e in ch.got] == [e.event_id for e in [*first, later]]
    assert w.pending_retry() == 0 and w.dropped == 0


def test_retry_buffer_is_bounded_and_drops_oldest_with_a_count() -> None:
    ch = FakeSink("clickhouse", fail=True)
    w = _writer(ch, None, max_retry_events=5)
    events = [_ev(i) for i in range(8)]
    for e in events:
        w.add(e)
    w.flush()
    assert w.pending_retry() == 5 and w.dropped == 3
    ch.fail = False
    w.flush()
    assert [e.event_id for e in ch.got] == [e.event_id for e in events[3:]]


def test_terminal_event_still_flushes_immediately_during_outage() -> None:
    ch, spill = FakeSink("clickhouse", fail=True), FakeSink("spill")
    w = _writer(ch, spill)
    w.add(_ev(0))
    w.add(_ev(1, event_type="run_completed"))
    assert len(spill.got) == 2  # no explicit flush needed


class FlakyClient:
    def __init__(self) -> None:
        self.fail = True
        self.inserts = 0

    def insert(self, *_a: Any, **_k: Any) -> None:
        self.inserts += 1
        if self.fail:
            raise ConnectionError("clickhouse restarting")


def test_circuit_breaker_fails_fast_then_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    import worker.engine.trace_sinks as ts

    now = [1000.0]
    monkeypatch.setattr(ts.time, "monotonic", lambda: now[0])
    client = FlakyClient()
    sink = ClickHouseSink(client, cooldown_s=2.0)
    with pytest.raises(ConnectionError):
        sink.write([_ev(0)])
    with pytest.raises(SinkUnavailable):  # within cool-down: no network attempt
        sink.write([_ev(1)])
    assert client.inserts == 1
    now[0] += 2.1
    client.fail = False
    sink.write([_ev(2)])
    assert client.inserts == 2 and sink._open_until == 0.0


def test_lazy_client_connects_once_clickhouse_is_back() -> None:
    attempts = {"n": 0}
    real = FlakyClient()
    real.fail = False

    def factory() -> FlakyClient:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("not up yet")
        return real

    lazy = LazyClickHouseClient(factory)
    with pytest.raises(ConnectionError):
        lazy.insert("trace_events", [])
    lazy.insert("trace_events", [])
    lazy.insert("trace_events", [])
    assert attempts["n"] == 2 and real.inserts == 2


def _clickhouse_mode(monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> Any:
    """Pin the settings these tests depend on, whatever the environment says
    (CI's worker job runs with CLICKHOUSE_ENABLED=false)."""
    import worker.consumer as consumer

    settings = consumer.get_settings().model_copy(update={
        "clickhouse_enabled": enabled, "trace_storage": "clickhouse" if enabled else "postgres",
        "trace_spill_enabled": True})
    monkeypatch.setattr(consumer, "get_settings", lambda: settings)
    return settings


def test_consumer_uses_lazy_client_when_clickhouse_is_down_at_start(monkeypatch: pytest.MonkeyPatch) -> None:
    import worker.consumer as consumer

    def down() -> Any:
        raise ConnectionError("refused")

    settings = _clickhouse_mode(monkeypatch, enabled=True)
    monkeypatch.setattr(consumer, "get_clickhouse", down)
    client = consumer._build_clickhouse()
    assert isinstance(client, LazyClickHouseClient)
    writer = consumer._build_writer(settings, client)
    assert [s.name for s in writer.sinks] == ["clickhouse"]
    assert writer.spill is not None and writer.spill.table == "trace_event_spill"
    assert writer.drainer is not None


def test_consumer_does_not_touch_clickhouse_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    import worker.consumer as consumer

    def never() -> Any:
        raise AssertionError("ClickHouse must not be contacted when CLICKHOUSE_ENABLED=false")

    _clickhouse_mode(monkeypatch, enabled=False)
    monkeypatch.setattr(consumer, "get_clickhouse", never)
    assert consumer._build_clickhouse() is None


# --- Postgres spill table + drainer (real database) -------------------------

@pytest.fixture
def spill_rows() -> Any:
    ids: list[str] = []
    yield ids
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM trace_event_spill WHERE event_id = ANY(:ids)"), {"ids": ids})


def _spilled_ids(ids: list[str]) -> set[str]:
    with engine.connect() as conn:
        return set(conn.execute(text("SELECT event_id FROM trace_event_spill WHERE event_id = ANY(:ids)"),
                                {"ids": ids}).scalars())


def test_spill_to_postgres_then_drain_back(spill_rows: list[str]) -> None:
    run_id = str(uuid.uuid4())
    events = [_ev(i, run_id) for i in range(4)]
    spill_rows.extend(e.event_id for e in events)
    w = _writer(FakeSink("clickhouse", fail=True), PostgresSink(engine, table="trace_event_spill"))
    for e in events:
        w.add(e)
    w.flush()
    w.flush()  # idempotent: nothing pending, no duplicates
    assert _spilled_ids(spill_rows) == set(spill_rows)

    # ClickHouse still down: the drain leaves every row in place.
    down = FakeSink("clickhouse", fail=True)
    with pytest.raises(ConnectionError):
        SpillDrainer(engine, down, batch=2, run_ids=[run_id]).drain()
    assert _spilled_ids(spill_rows) == set(spill_rows)

    # ClickHouse back: rows move over (in batches) and leave the spill table.
    up = FakeSink("clickhouse")
    moved = SpillDrainer(engine, up, batch=2, run_ids=[run_id]).drain()
    mine = [e for e in up.got if e.run_id == run_id]
    assert moved == 4 and {e.event_id for e in mine} == set(spill_rows)
    assert [e.metadata_json["i"] for e in sorted(mine, key=lambda e: e.timestamp)] == [0, 1, 2, 3]
    assert _spilled_ids(spill_rows) == set()


def test_postgres_sink_rejects_unknown_tables() -> None:
    with pytest.raises(ValueError):
        PostgresSink(engine, table="users; drop table x")


def test_trace_retention_is_opt_in() -> None:
    from worker.clickhouse import apply_retention

    class Client:
        def __init__(self) -> None:
            self.commands: list[str] = []

        def command(self, sql: str) -> None:
            self.commands.append(sql)

    c = Client()
    assert apply_retention(c, 0) is False and c.commands == []  # default: keep everything
    assert apply_retention(c, 30) is True
    assert c.commands == ["ALTER TABLE trace_events MODIFY TTL toDateTime(timestamp) + INTERVAL 30 DAY"]
