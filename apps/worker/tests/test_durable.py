"""Durable execution: Redis Streams delivery, leases, fencing, checkpoints, recovery.

Integration tests against the real local Redis and Postgres (committed rows,
cleaned up per test). Process death is simulated with ``faults.InjectedCrash``,
a BaseException that bypasses every ``except Exception`` handler, so no
cleanup, acknowledgement or lease release runs; real ``os._exit`` kills are
exercised by the Phase 5 benchmark suite.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from typing import Any

import pytest
import redis
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError

from worker import faults
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import get_settings
from worker.consumer import Worker
from worker.db import SessionLocal
from worker.dispatcher import SWEEP_LOCK_KEY, sweep
from worker.engine.nodes import agent_node
from worker.engine.run_store import LeaseLostError, RunStore
from worker.faults import InjectedCrash
from worker.models import NodeExecution, Workflow, WorkflowRun, WorkflowVersion
from worker.queue import RunQueue

# --- fixtures -------------------------------------------------------------


@pytest.fixture
def r() -> redis.Redis:
    client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis not available")
    return client


@pytest.fixture
def stream(r: redis.Redis):
    key = f"test:stream:{uuid.uuid4().hex[:10]}"
    yield key
    r.delete(key, f"{key}:dlq", SWEEP_LOCK_KEY)


@pytest.fixture
def settings():
    s = get_settings().model_copy()
    s.lease_ttl_seconds = 2.0
    s.heartbeat_interval_seconds = 0.3
    s.visibility_timeout_ms = 0  # reclaim immediately in tests
    s.reclaim_interval_seconds = 0.0
    s.sweep_interval_seconds = 10_000.0  # sweeper only when called explicitly
    s.max_deliveries = 5
    s.dispatch_grace_seconds = 0.0
    s.redispatch_after_seconds = 0.0
    s.orphan_grace_seconds = 0.0
    return s


@pytest.fixture
def calls(monkeypatch):
    """Count real provider calls per node (the expensive, at-least-once part)."""
    counter: Counter[str] = Counter()
    lock = threading.Lock()

    class CountingProvider(MockModelProvider):
        def __init__(self, delay_ms: int = 0) -> None:
            super().__init__(delay_ms=delay_ms)

        def generate(self, *, model, messages, temperature=0.2, max_tokens=512):
            node = messages[0]["content"]  # prompt carries the node id (see _graph)
            with lock:
                counter[node] += 1
            return super().generate(
                model=model, messages=messages, temperature=temperature, max_tokens=max_tokens
            )

    state = {"delay": 0}
    monkeypatch.setattr(
        agent_node, "get_provider", lambda settings=None: CountingProvider(state["delay"])
    )
    counter.state = state  # type: ignore[attr-defined]
    return counter


@pytest.fixture
def created():
    ids: list[uuid.UUID] = []
    yield ids
    with SessionLocal() as db:
        if ids:
            db.execute(delete(Workflow).where(Workflow.id.in_(ids)))
            db.commit()


def _graph(n_agents: int = 3) -> dict[str, Any]:
    nodes = [{"id": "in", "type": "input", "config": {}}]
    edges = []
    prev = "in"
    for i in range(n_agents):
        nid = f"a{i}"
        nodes.append({"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid}})
        edges.append({"id": f"e{i}", "source": prev, "target": nid})
        prev = nid
    nodes.append({"id": "out", "type": "output", "config": {}})
    edges.append({"id": "eo", "source": prev, "target": "out"})
    return {"nodes": nodes, "edges": edges}


def _make_run(created, graph=None, *, status="queued", **fields) -> uuid.UUID:
    with SessionLocal() as db:
        wf = Workflow(name="durable-test")
        db.add(wf)
        db.flush()
        v = WorkflowVersion(workflow_id=wf.id, version_number=1, graph_json=graph or _graph())
        db.add(v)
        db.flush()
        wf.current_version_id = v.id
        run = WorkflowRun(
            workflow_id=wf.id,
            workflow_version_id=v.id,
            status=status,
            input_json={"query": "go"},
            run_config_json={"max_cost_usd": 1.0},
            **fields,
        )
        db.add(run)
        db.commit()
        created.append(wf.id)
        return run.id


def _job(run_id: uuid.UUID) -> dict[str, Any]:
    return {"run_id": str(run_id), "run_config": {}}


def _worker(r, stream, settings, name: str) -> Worker:
    w = Worker(r, SessionLocal, None, settings=settings, worker_id=name, stream=stream)
    w.queue.ensure_group()
    return w


def _run(run_id: uuid.UUID) -> WorkflowRun:
    with SessionLocal() as db:
        return db.get(WorkflowRun, run_id)


def _nodes(run_id: uuid.UUID) -> dict[str, NodeExecution]:
    with SessionLocal() as db:
        rows = db.scalars(select(NodeExecution).where(NodeExecution.run_id == run_id)).all()
        return {n.node_id: n for n in rows}


def _pending(r, stream, settings) -> int:
    return r.xpending(stream, settings.run_consumer_group)["pending"]


def _expire_lease(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        db.execute(
            text("UPDATE workflow_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = :id"),
            {"id": run_id},
        )
        db.commit()


def _crash(worker: Worker, point: str, *, skip: int = 0) -> None:
    faults.arm(point, skip=skip)
    try:
        with pytest.raises(InjectedCrash):
            worker.tick(block_ms=200)
    finally:
        faults.disarm_all()


def _recover(r, stream, settings, run_id) -> Worker:
    """A second worker takes over after the crashed owner's lease expires."""
    _expire_lease(run_id)
    w2 = _worker(r, stream, settings, "worker-B")
    w2.tick(block_ms=200)
    return w2


# --- happy path & duplicates -------------------------------------------------


def test_stream_job_completes_and_is_acked(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    run = _run(run_id)
    assert run.status == "completed"
    assert run.attempt_count == 1 and run.fencing_token == 1
    assert run.lease_owner is None
    assert _pending(r, stream, settings) == 0
    nodes = _nodes(run_id)
    assert {n.status for n in nodes.values()} == {"completed"}
    assert all(n.attempt_count == 1 for n in nodes.values())
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_duplicate_delivery_does_not_reexecute(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.queue.publish(_job(run_id))  # e.g. outbox re-dispatch
    w.tick(block_ms=200)
    w.tick(block_ms=200)
    assert w.stats["completed"] == 1
    assert w.stats["duplicate"] == 1
    assert _pending(r, stream, settings) == 0
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_concurrent_acquire_admits_exactly_one(created):
    run_id = _make_run(created)
    winners: list[str] = []
    barrier = threading.Barrier(8)

    def contend(i: int) -> None:
        with SessionLocal() as db:
            barrier.wait()
            if RunStore(db).acquire(run_id, f"w{i}", 30) is not None:
                winners.append(f"w{i}")

    threads = [threading.Thread(target=contend, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(winners) == 1
    assert _run(run_id).fencing_token == 1


# --- crash at each point -------------------------------------------------------


def test_crash_after_acquire_is_recovered(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    _crash(w1, "after_acquire")
    assert _run(run_id).status == "running"
    assert _pending(r, stream, settings) == 1  # not acknowledged

    w2 = _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert w2.stats["recovered"] == 1
    assert run.status == "completed"
    assert run.attempt_count == 2 and run.fencing_token == 2
    assert _pending(r, stream, settings) == 0
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_crash_after_model_response_before_checkpoint_reexecutes_that_step_only(
    r, stream, settings, created, calls
):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    # Hits: in(0), a0(1), a1(2) -> crash after a1's model call returned.
    _crash(w1, "after_node_execute", skip=2)
    nodes = _nodes(run_id)
    assert nodes["a0"].status == "completed"
    assert nodes["a1"].status == "running"  # result never became durable

    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    nodes = _nodes(run_id)
    assert run.status == "completed"
    # a0 was reused; a1 re-executed (at-least-once for un-checkpointed steps).
    assert calls == Counter({"a0": 1, "a1": 2, "a2": 1})
    assert nodes["a1"].attempt_count == 2
    assert [a["status"] for a in nodes["a1"].attempts_json] == ["interrupted", "completed"]
    assert nodes["a0"].attempt_count == 1


def test_crash_after_checkpoint_reuses_completed_steps(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    _crash(w1, "after_checkpoint", skip=2)  # after a1 checkpointed

    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})
    assert all(n.attempt_count == 1 for n in _nodes(run_id).values())


def test_crash_before_completion_reuses_every_step(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    _crash(w1, "before_complete")
    assert _run(run_id).status == "running"

    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert run.status == "completed"
    assert run.output_json is not None
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_crash_after_completion_before_ack_is_deduplicated(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    _crash(w1, "after_complete_before_ack")
    assert _run(run_id).status == "completed"
    assert _pending(r, stream, settings) == 1

    w2 = _worker(r, stream, settings, "worker-B")
    w2.tick(block_ms=200)
    assert w2.stats["duplicate"] == 1  # acknowledged, not re-run
    assert _pending(r, stream, settings) == 0
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_crash_during_model_call_charges_inflight_reservation(
    r, stream, settings, created, monkeypatch
):
    """Process death inside the provider call: the persisted reservation is charged."""
    run_id = _make_run(created, _graph(1))

    class DyingProvider(MockModelProvider):
        def generate(self, **kw):
            raise InjectedCrash("died mid-call")

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: DyingProvider())
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w1.tick(block_ms=200)
    reserved = _run(run_id).budget_json["reserved_usd"]
    assert reserved > 0  # reservation was durable before the call started

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: MockModelProvider())
    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert run.status == "completed"
    # The new owner starts from consumed + in-flight reservation (conservative).
    assert run.budget_json["consumed_usd"] >= reserved


# --- fencing ----------------------------------------------------------------------


def test_stale_worker_cannot_write_after_takeover(created):
    run_id = _make_run(created)
    with SessionLocal() as db_a, SessionLocal() as db_b:
        store_a, store_b = RunStore(db_a), RunStore(db_b)
        lease_a = store_a.acquire(run_id, "A", 30)
        run_a = store_a.get_run(run_id)
        row_a = store_a.node_started(
            lease_a, run=run_a, node_id="in", node_type="input", node_input={}, depends_on=[]
        )
        _expire_lease(run_id)  # A stalls (e.g. long GC pause) past its lease
        lease_b = store_b.acquire(run_id, "B", 30)
        assert lease_b.fencing_token == lease_a.fencing_token + 1
        run_b = store_b.get_run(run_id)
        store_b.finish(lease_b, run_b, "completed", output_json={"by": "B"})

        with pytest.raises(LeaseLostError):
            store_a.node_finished(lease_a, row_a, status="completed", output={"by": "A"})
        with pytest.raises(LeaseLostError):
            store_a.finish(lease_a, run_a, "failed", error_message="stale A")
        assert lease_a.lost.is_set()

    run = _run(run_id)
    assert run.status == "completed"
    assert run.output_json == {"by": "B"}
    assert _nodes(run_id)["in"].status == "running"  # A's stale checkpoint was rejected


def test_heartbeat_keeps_long_run_owned(r, stream, settings, created, calls):
    """A step longer than the lease TTL survives because the heartbeat renews it."""
    settings.lease_ttl_seconds = 1.0
    settings.heartbeat_interval_seconds = 0.25
    calls.state["delay"] = 1500  # type: ignore[attr-defined]
    run_id = _make_run(created, _graph(1))
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))

    contender_results: list[bool] = []

    def contend() -> None:
        time.sleep(1.2)  # past the original TTL
        with SessionLocal() as db:
            contender_results.append(RunStore(db).acquire(run_id, "B", 1.0) is not None)

    t = threading.Thread(target=contend)
    t.start()
    w1.tick(block_ms=200)
    t.join()
    assert contender_results == [False]
    run = _run(run_id)
    assert run.status == "completed" and run.attempt_count == 1


# --- dead letters, outbox, orphans, shutdown, outages ----------------------------


def test_poison_message_is_dead_lettered(r, stream, settings, created):
    run_id = _make_run(created)
    settings.max_deliveries = 1
    w = _worker(r, stream, settings, "worker-A")
    msg_id = w.queue.publish(_job(run_id))
    # Deliver once and "lose" it (crash), then once more via reclaim -> 2 > 1.
    w.queue.read(count=1, block_ms=100)
    w.tick(block_ms=100)
    assert w.stats["dead_lettered"] == 1
    run = _run(run_id)
    assert run.status == "dead_lettered"
    dlq = r.xrange(f"{stream}:dlq")
    assert dlq and dlq[0][1]["original_id"] == msg_id
    assert _pending(r, stream, settings) == 0


def test_invalid_payload_is_dead_lettered(r, stream, settings):
    w = _worker(r, stream, settings, "worker-A")
    r.xadd(stream, {"job": "not json{"})
    w.tick(block_ms=100)
    assert w.stats["invalid"] == 1
    assert r.xlen(f"{stream}:dlq") == 1


def test_outbox_sweeper_dispatches_unpublished_run(r, stream, settings, created, calls):
    """API committed the run but died (or Redis failed) before XADD."""
    run_id = _make_run(created, dispatched_at=None)
    w = _worker(r, stream, settings, "worker-A")
    r.delete(SWEEP_LOCK_KEY)
    counts = sweep(SessionLocal, w.queue, r, settings, "test")
    assert counts["dispatched"] >= 1
    assert _run(run_id).dispatched_at is not None
    for _ in range(counts["dispatched"]):
        w.tick(block_ms=200)
    assert _run(run_id).status == "completed"


def test_outbox_sweeper_redispatches_orphaned_running_run(r, stream, settings, created, calls):
    """A running run whose owner died and whose message was lost."""
    run_id = _make_run(created)
    with SessionLocal() as db:
        RunStore(db).acquire(run_id, "dead-worker", 30)
    _expire_lease(run_id)
    with SessionLocal() as db:
        db.execute(text("UPDATE workflow_runs SET dispatched_at = clock_timestamp() - interval '1 hour' WHERE id = :id"), {"id": run_id})
        db.commit()
    w = _worker(r, stream, settings, "worker-A")
    r.delete(SWEEP_LOCK_KEY)
    counts = sweep(SessionLocal, w.queue, r, settings, "test")
    assert counts["orphans_redispatched"] >= 1
    for _ in range(counts["orphans_redispatched"] + counts["dispatched"]):
        w.tick(block_ms=200)
    run = _run(run_id)
    assert run.status == "completed" and run.attempt_count == 2


def test_graceful_shutdown_hands_off_at_step_boundary(r, stream, settings, created, calls):
    run_id = _make_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))

    # Request handoff as soon as a0 is checkpointed.
    original = RunStore.node_finished

    def finished_then_stop(self, lease, row, **kw):
        original(self, lease, row, **kw)
        if row.node_id == "a0":
            w1.request_stop(grace_seconds=0)

    RunStore.node_finished = finished_then_stop  # type: ignore[method-assign]
    try:
        w1.tick(block_ms=200)
    finally:
        RunStore.node_finished = original  # type: ignore[method-assign]
    assert w1.stats["handoff"] == 1
    assert _run(run_id).status == "running"
    assert _pending(r, stream, settings) == 0  # original acked, fresh message published

    w2 = _worker(r, stream, settings, "worker-B")
    w2.tick(block_ms=200)  # lease was released immediately: no wait
    run = _run(run_id)
    assert run.status == "completed" and run.attempt_count == 2
    assert calls == Counter({"a0": 1, "a1": 1, "a2": 1})


def test_postgres_outage_leaves_message_pending(r, stream, settings, created, monkeypatch):
    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))

    def down(*_a, **_k):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(RunStore, "acquire", down)
    w.tick(block_ms=200)
    assert w.stats["db_unavailable"] == 1
    assert _pending(r, stream, settings) == 1  # retried later
    monkeypatch.undo()


def test_redis_outage_is_survived(settings):
    class FlakyQueue:
        def __init__(self) -> None:
            self.calls = 0

        def ensure_group(self) -> None: ...

        def reclaim(self, **_kw):
            return []

        def read(self, **_kw):
            self.calls += 1
            if self.calls == 1:
                raise redis.exceptions.ConnectionError("connection refused")
            return []

    w = Worker.__new__(Worker)
    w.settings = settings
    w.queue = FlakyQueue()
    w.stop_event = threading.Event()
    w.stats = Counter()
    w._last_reclaim = w._last_sweep = time.monotonic()
    w.session_factory = SessionLocal
    original_sleep = time.sleep
    try:
        import worker.consumer as consumer_mod

        consumer_mod.time.sleep = lambda _s: None
        w.run(stop_after=0, block_ms=0)  # first loop iteration raises then continues
    finally:
        consumer_mod.time.sleep = original_sleep
    assert w.stats["redis_errors"] == 1


def test_queue_stats_report_pending_and_dlq(r, stream, settings):
    q = RunQueue(r, stream=stream, group=settings.run_consumer_group, consumer="c")
    q.ensure_group()
    q.publish({"run_id": str(uuid.uuid4())})
    q.read(count=1, block_ms=100)
    stats = q.stats()
    assert stats["length"] == 1
    assert stats["pending"] == 1
    assert stats["dead_letter_length"] == 0
