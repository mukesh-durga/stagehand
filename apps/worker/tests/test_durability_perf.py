"""Phase 21 optimizations keep the guarantees they touch.

- The fence folded into budget writes still refuses stale owners.
- Cancellation read by fences still stops the next step from starting.
- Skipping the step-row lookup on a first attempt still reuses rows on recovery.
- The asynchronous live publisher keeps order, stays bounded, and flushes
  terminal events.
- The multi-row Postgres trace insert is one statement and stays idempotent.
"""

from __future__ import annotations

import json
import threading
import time


import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from worker.engine import orchestrator
from worker.engine.budget import BudgetLedger
from worker.engine.run_store import CancelRequestedError, LeaseLostError, RunStore
from worker.engine.trace import TraceEvent
from worker.engine.trace_sinks import DEFAULT_LIVE_TTL_SECONDS, LivePublisher, PostgresSink
from worker.models import NodeExecution

from .test_scheduler import Tracker, _agent, _use

LINEAR = {
    "nodes": [{"id": "in", "type": "input", "config": {}}, _agent("a0"), _agent("a1"),
              {"id": "out", "type": "output", "config": {}}],
    "edges": [{"id": "e0", "source": "in", "target": "a0"}, {"id": "e1", "source": "a0", "target": "a1"},
              {"id": "e2", "source": "a1", "target": "out"}],
}


def _acquired(db_session: Session, make_run, worker: str = "w1"):
    run = make_run(LINEAR, input_json={"query": "q"})
    store = RunStore(db_session)
    lease = store.acquire(run.id, worker, 30)
    assert lease is not None
    return run, store, lease


# --- fenced budget writes -------------------------------------------------------------


def test_folded_budget_write_refuses_a_superseded_owner(db_session: Session, make_run) -> None:
    run, store, old = _acquired(db_session, make_run)
    db_session.execute(text("UPDATE workflow_runs SET lease_expires_at = clock_timestamp() - interval '1 s' "
                            "WHERE id = :id"), {"id": run.id})
    new = store.acquire(run.id, "w2", 30)
    assert new is not None and new.fencing_token > old.fencing_token
    ledger = BudgetLedger()
    with pytest.raises(LeaseLostError):
        store.save_budget(old, run, ledger)  # stale token: no row matches the fenced UPDATE
    assert old.lost.is_set()
    store.save_budget(new, run, ledger)  # the current owner still writes
    stored = db_session.execute(text("SELECT budget_json FROM workflow_runs WHERE id = :id"),
                                {"id": run.id}).scalar()
    assert stored == run.budget_json


def test_budget_write_is_one_statement_instead_of_two(db_session: Session, make_run) -> None:
    run, store, lease = _acquired(db_session, make_run)
    statements: list[str] = []

    def record(conn, cursor, statement, *a):  # type: ignore[no-untyped-def]
        statements.append(statement.split()[0].upper())

    engine = db_session.get_bind().engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        store.save_budget(lease, run, BudgetLedger())
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert [s for s in statements if s in ("SELECT", "UPDATE")] == ["UPDATE"]


# --- cancellation via fences --------------------------------------------------------------


def test_fences_report_cancellation_and_no_step_starts_after_it(db_session: Session, make_run) -> None:
    run, store, lease = _acquired(db_session, make_run)
    db_session.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                       {"id": run.id})
    with pytest.raises(CancelRequestedError):
        store.node_started(lease, run=run, node_id="a0", node_type="agent", node_input={}, depends_on=[])
    assert lease.cancel_seen.is_set() and lease.halt.is_set()
    assert db_session.scalar(select(NodeExecution).where(NodeExecution.run_id == run.id)) is None


def test_cancel_recorded_between_steps_stops_the_next_step(db_session: Session, make_run, monkeypatch) -> None:
    """The scheduler skips its own SELECT after a fenced write, so the next
    step's atomic check is what must stop it."""
    tracker = Tracker(delay_ms=10)
    _use(monkeypatch, tracker)
    run = make_run(LINEAR, input_json={"query": "go"})
    original = orchestrator.RunStore.node_finished
    selects = {"n": 0}
    original_cancel = orchestrator.RunStore.cancel_requested

    def counting_cancel(self, run_id):  # type: ignore[no-untyped-def]
        selects["n"] += 1
        return original_cancel(self, run_id)

    def finished_then_cancel(self, lease, row, **kw):  # type: ignore[no-untyped-def]
        original(self, lease, row, **kw)
        if row.node_id == "a0":
            self.db.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() "
                                 "WHERE id = :id"), {"id": run.id})

    monkeypatch.setattr(orchestrator.RunStore, "node_finished", finished_then_cancel)
    monkeypatch.setattr(orchestrator.RunStore, "cancel_requested", counting_cancel)
    from worker.engine.trace_emitter import TraceEmitter

    orchestrator.execute_run(db_session, run, {"max_cost_usd": 1.0}, TraceEmitter.from_run(run))
    assert run.status == "cancelled"
    started = {r.node_id for r in db_session.scalars(select(NodeExecution).where(NodeExecution.run_id == run.id))}
    assert started == {"a0"}  # a1 never started
    assert tracker.calls == ["a0"]


# --- first-attempt step rows ----------------------------------------------------------------


def test_step_rows_are_created_on_first_attempt_and_reused_on_recovery(db_session: Session, make_run) -> None:
    run, store, lease = _acquired(db_session, make_run)
    row = store.node_started(lease, run=run, node_id="a0", node_type="agent", node_input={}, depends_on=[])
    assert row.attempt_count == 1
    db_session.execute(text("UPDATE workflow_runs SET lease_expires_at = clock_timestamp() - interval '1 s' "
                            "WHERE id = :id"), {"id": run.id})
    second = store.acquire(run.id, "w2", 30)
    assert second is not None and second.attempt == 2
    again = store.node_started(second, run=run, node_id="a0", node_type="agent", node_input={}, depends_on=[])
    assert again.id == row.id and again.attempt_count == 2
    assert [a["status"] for a in again.attempts_json] == ["interrupted", "running"]


# --- live publisher -------------------------------------------------------------------------


class _FakeRedis:
    def __init__(self, delay_s: float = 0.0, fail: bool = False) -> None:
        self.lists: dict[str, list[str]] = {}
        self.expired: set[str] = set()
        self.ttls: dict[str, int] = {}
        self.delay_s, self.fail = delay_s, fail
        self.pipelines = 0
        self.lock = threading.Lock()

    def pipeline(self, transaction: bool = False):  # type: ignore[no-untyped-def]
        fake = self

        class Pipe:
            def __init__(self) -> None:
                self.ops: list[tuple] = []

            def rpush(self, key, value):  # type: ignore[no-untyped-def]
                self.ops.append(("rpush", key, value))

            def expire(self, key, ttl):  # type: ignore[no-untyped-def]
                self.ops.append(("expire", key, ttl))

            def execute(self):  # type: ignore[no-untyped-def]
                time.sleep(fake.delay_s)
                if fake.fail:
                    raise ConnectionError("redis down")
                with fake.lock:
                    fake.pipelines += 1
                    for op in self.ops:
                        if op[0] == "rpush":
                            fake.lists.setdefault(op[1], []).append(op[2])
                        else:
                            fake.expired.add(op[1])
                            fake.ttls[op[1]] = op[2]

        return Pipe()


def test_live_publisher_keeps_per_run_order_and_flushes_terminal_events() -> None:
    redis = _FakeRedis(delay_s=0.002)
    pub = LivePublisher(redis)
    for i in range(500):
        pub.publish("run:a:events", json.dumps({"i": i}), terminal=False)
        pub.publish("run:b:events", json.dumps({"i": i}), terminal=False)
    pub.publish("run:a:events", json.dumps({"i": "end"}), terminal=True)  # waits until pushed
    a = [json.loads(x)["i"] for x in redis.lists["run:a:events"]]
    assert a == [*range(500), "end"] and "run:a:events" in redis.expired
    assert pub.flush(timeout_s=5)
    assert [json.loads(x)["i"] for x in redis.lists["run:b:events"]] == list(range(500))
    assert redis.pipelines < 1001  # batched under load
    pub.close()


def test_live_list_ttl_is_short_and_configurable() -> None:
    """Phase 24: a 24 h TTL let Redis grow to ~rate x 24 h x 14 KB under sustained
    load. Ended runs' lists now expire after minutes (history is in the trace
    store), and the worker passes LIVE_EVENTS_TTL_SECONDS through."""
    from worker.config import Settings

    assert DEFAULT_LIVE_TTL_SECONDS <= 3600
    assert Settings().live_events_ttl_seconds == DEFAULT_LIVE_TTL_SECONDS
    for ttl in (DEFAULT_LIVE_TTL_SECONDS, 60):
        redis = _FakeRedis()
        pub = LivePublisher(redis) if ttl == DEFAULT_LIVE_TTL_SECONDS else LivePublisher(redis, live_ttl_s=ttl)
        pub.publish("run:a:events", "{}", terminal=False)
        assert pub.flush(timeout_s=5) and "run:a:events" not in redis.ttls  # running: no expiry
        pub.publish("run:a:events", "{}", terminal=True)
        assert redis.ttls["run:a:events"] == ttl
        pub.close()


def test_live_publisher_is_bounded_and_drops_instead_of_growing() -> None:
    redis = _FakeRedis(delay_s=0.2)
    pub = LivePublisher(redis, max_pending=5, max_batch=1, put_timeout_s=0.01)
    for i in range(50):
        pub.publish("run:x:events", str(i), terminal=False)
    assert pub.dropped > 0 and pub._q.qsize() <= 5
    pub.close(timeout_s=0.1)


def test_live_publisher_survives_redis_failures() -> None:
    pub = LivePublisher(_FakeRedis(fail=True))
    pub.publish("run:x:events", "1", terminal=True)  # returns after the failed attempt
    assert pub.failed_batches == 1 and pub.flush(timeout_s=1)
    pub.close()


# --- Postgres trace sink ---------------------------------------------------------------------


def _events(n: int, run_id: str) -> list[TraceEvent]:
    from datetime import datetime, timezone
    from uuid import uuid4

    wf, v = str(uuid4()), str(uuid4())
    return [TraceEvent(event_id=str(uuid4()), run_id=run_id, workflow_id=wf, workflow_version_id=v,
                       node_id=f"n{i}", event_type="node_started", status="running",
                       timestamp=datetime.now(timezone.utc), metadata_json={"seq": i})
            for i in range(n)]


def test_postgres_trace_sink_writes_a_batch_in_one_statement_per_500_rows() -> None:
    from uuid import uuid4

    from worker.db import engine

    run_id = str(uuid4())
    events = _events(620, run_id)
    inserts: list[str] = []

    def record(conn, cursor, statement, params, context, executemany):  # type: ignore[no-untyped-def]
        if statement.lstrip().upper().startswith("INSERT INTO TRACE_EVENTS_PG"):
            inserts.append("many" if executemany else "one")

    event.listen(engine, "before_cursor_execute", record)
    sink = PostgresSink(engine)
    try:
        sink.write(events)
        sink.write(events[:10])  # re-delivery: ON CONFLICT DO NOTHING
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT count(*), max((metadata_json->>'seq')::int) FROM trace_events_pg "
                                     "WHERE run_id = :r"), {"r": run_id}).one()
        assert tuple(rows) == (620, 619)
        assert inserts == ["one", "one", "one"]  # 500 + 120, then 10; never executemany
    finally:
        event.remove(engine, "before_cursor_execute", record)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM trace_events_pg WHERE run_id = :r"), {"r": run_id})


