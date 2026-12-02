"""Phase 15: distributed-execution defects found by the Phase 14 audit.

Each test reproduces an audit finding on real Postgres + real Redis Streams and
failed before its fix (docs/audit/IMPLEMENTATION_AUDIT.md):

* A-DX-1  a DB error in the middle of a run crashed the worker process
* A-DX-2  a checkpoint write could overwrite a newer budget reservation
* A-DX-3  duplicate messages could dead-letter a live / recoverable run
"""

from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from worker.ai.providers.mock_provider import MockModelProvider
from worker.db import SessionLocal
from worker.engine import run_store
from worker.engine.nodes import agent_node
from worker.engine.run_store import RunStore

from .durable_support import (
    _expire_lease,
    _job,
    _make_run,
    _nodes,
    _pending,
    _recover,
    _run,
    _worker,
)


def _patch_node_finished(monkeypatch, node_id: str, hook) -> None:
    original = RunStore.node_finished

    def wrapped(self, lease, row, **kw):
        if row.node_id == node_id and kw.get("status") == "completed":
            return hook(original, self, lease, row, kw)
        return original(self, lease, row, **kw)

    monkeypatch.setattr(RunStore, "node_finished", wrapped)


# --- A-DX-1: database errors mid-run ------------------------------------------


def test_db_statement_error_mid_run_fails_the_run_cleanly(r, stream, settings, created, calls, monkeypatch):
    """A deterministic DB error (here a real failed statement, as a JSONB-rejected
    output would produce) used to leave the session aborted; the failure path then
    raised InvalidRequestError/InternalError and killed the worker process."""
    run_id = _make_run(created)

    def boom(original, self, lease, row, kw):
        with self.lock:
            self.db.execute(text("SELECT 1/0"))  # real server-side error

    _patch_node_finished(monkeypatch, "a1", boom)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)  # must not raise

    run = _run(run_id)
    assert run.status == "failed"
    assert "division by zero" in (run.error_message or "")
    assert run.lease_owner is None
    assert _pending(r, stream, settings) == 0  # terminal -> acked


def test_lost_commit_response_mid_run_leaves_run_recoverable(r, stream, settings, created, calls, monkeypatch):
    """The checkpoint commit lands but the connection drops before the response:
    the worker must neither crash nor fail the run. It leaves the message pending
    and recovery reuses the checkpoint (no repeated provider call)."""
    run_id = _make_run(created)
    state = {"done": False}

    def lost_response(original, self, lease, row, kw):
        original(self, lease, row, **kw)  # committed
        if not state["done"]:
            state["done"] = True
            raise OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))

    _patch_node_finished(monkeypatch, "a1", lost_response)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)  # must not raise

    assert _run(run_id).status == "running"  # not failed: the store was unavailable
    assert _pending(r, stream, settings) == 1  # left for redelivery
    assert _nodes(run_id)["a1"].status == "completed"

    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    assert calls["a1"] == 1  # checkpoint reused, provider not called again
    assert _pending(r, stream, settings) == 0


# --- A-DX-2: budget snapshot ordering -----------------------------------------


def _parallel_graph() -> dict:
    agent = lambda nid: {"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid, "maxRetries": 0}}  # noqa: E731
    return {
        "nodes": [{"id": "in", "type": "input", "config": {}}, agent("a"), agent("b"),
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "in", "target": "b"},
                  {"id": "3", "source": "a", "target": "out"}, {"id": "4", "source": "b", "target": "out"}],
    }


def test_checkpoint_never_overwrites_a_newer_reservation(r, stream, settings, created, monkeypatch):
    """Branch a's checkpoint snapshot was taken before branch b reserved budget, but
    written after b's reservation was persisted: the DB then showed no in-flight
    spend for b, and a crash at that point lost b's charge on recovery."""
    run_id = _make_run(created, _parallel_graph())
    with SessionLocal() as db:
        db.execute(text("""UPDATE workflow_runs SET run_config_json = '{"max_cost_usd": 1.0, "max_concurrency": 2}' WHERE id = :id"""), {"id": run_id})
        db.commit()
    go_b, b_in_flight, release_b = threading.Event(), threading.Event(), threading.Event()

    class Provider(MockModelProvider):
        def generate(self, *, model, messages, temperature=0.2, max_tokens=512):
            if messages[0]["content"] == "b":
                b_in_flight.set()  # reservation already persisted (metering)
                release_b.wait(10)
            return super().generate(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens)

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Provider())
    original_metered = agent_node.metered_generate

    def metered(ledger, provider, **kw):
        if kw.get("node_id") == "b":
            go_b.wait(10)  # b reserves only after a's checkpoint has started
        return original_metered(ledger, provider, **kw)

    monkeypatch.setattr(agent_node, "metered_generate", metered)
    seen: dict = {}

    def checkpoint_a(original, self, lease, row, kw):
        go_b.set()
        assert b_in_flight.wait(10)
        original(self, lease, row, **kw)
        with SessionLocal() as db:
            seen["budget"] = db.execute(
                text("SELECT budget_json FROM workflow_runs WHERE id = :id"), {"id": run_id}
            ).scalar()
        release_b.set()

    _patch_node_finished(monkeypatch, "a", checkpoint_a)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    assert _run(run_id).status == "completed"
    assert seen["budget"]["reserved_tokens"] > 0, seen["budget"]  # b's in-flight reservation survives


# --- A-DX-3: duplicate deliveries and dead-lettering ----------------------------


def test_duplicate_of_live_run_is_not_dead_lettered(r, stream, settings, created):
    run_id = _make_run(created)
    with SessionLocal() as db:
        assert RunStore(db).acquire(run_id, "owner", 30) is not None  # live owner
    settings.max_deliveries = 0  # every delivery of the duplicate is "too many"
    w = _worker(r, stream, settings, "worker-B")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    assert _run(run_id).status == "running"
    assert r.xlen(f"{stream}:dlq") == 0  # no misleading DLQ entry
    assert w.stats.get("dead_lettered", 0) == 0


def test_recoverable_run_is_recovered_not_dead_lettered(r, stream, settings, created, calls):
    """The owner crashed after one attempt; a duplicate message has been delivered
    many times. The run has been *attempted* only once: recover it."""
    run_id = _make_run(created)
    with SessionLocal() as db:
        assert RunStore(db).acquire(run_id, "crashed-owner", 30) is not None
    _expire_lease(run_id)
    settings.max_deliveries = 2
    w = _worker(r, stream, settings, "worker-B")
    msg_id = w.queue.publish(_job(run_id))
    w.queue.read(count=1, block_ms=100)  # delivery 1 (lost)
    for _ in range(2):  # deliveries 2, 3: the message bounced around
        r.xclaim(stream, settings.run_consumer_group, "someone", 0, [msg_id])
    w.tick(block_ms=200)  # delivery 4 > 2, but the run was attempted only once

    run = _run(run_id)
    assert run.status == "completed" and run.attempt_count == 2
    assert r.xlen(f"{stream}:dlq") == 0


def test_run_attempted_too_often_is_dead_lettered(r, stream, settings, created):
    """Real poison: the run itself has already been started max_deliveries times
    (each owner died mid-run). The next acquisition dead-letters it, fenced."""
    run_id = _make_run(created)
    settings.max_deliveries = 2
    for i in range(2):
        with SessionLocal() as db:
            assert RunStore(db).acquire(run_id, f"crashed-{i}", 30) is not None
        _expire_lease(run_id)
    w = _worker(r, stream, settings, "worker-B")
    msg_id = w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    run = _run(run_id)
    assert run.status == "dead_lettered" and run.termination_reason == "dead_lettered"
    assert run.lease_owner is None
    assert r.xrange(f"{stream}:dlq")[0][1]["original_id"] == msg_id
    assert _pending(r, stream, settings) == 0


# --- usage accounting across crashes (A-TR-2, A-TR-3) ----------------------------


def _usage(run_id) -> list[tuple[str, str | None]]:
    with SessionLocal() as db:
        return [tuple(r) for r in db.execute(
            text("SELECT event_type, model_name FROM usage_events WHERE run_id = :id ORDER BY event_type"),
            {"id": run_id},
        )]


def test_recovered_run_records_usage_for_every_attempt(r, stream, settings, created, calls):
    """Steps completed by the crashed owner are reused from checkpoints; their
    per-model usage rows used to be missing (only the final attempt's events)."""
    from .durable_support import _crash

    run_id = _make_run(created)  # in -> a0 -> a1 -> a2 -> out
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    _crash(w, "after_checkpoint", skip=1)  # a0, a1 checkpointed; dies
    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    model_rows = [u for u in _usage(run_id) if u[0] == "model_usage"]
    assert len(model_rows) == 3, _usage(run_id)
    assert sum(calls.values()) == 3  # each step's provider call happened once


def test_usage_commits_with_the_terminal_state(r, stream, settings, created, calls):
    """Crash right after the terminal commit: usage must already be there, since
    redelivery acks the finished run as a duplicate and never records it."""
    from .durable_support import _crash

    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    _crash(w, "after_terminal_commit")
    assert _run(run_id).status == "completed"
    _recover(r, stream, settings, run_id)  # duplicate delivery -> acked
    rows = _usage(run_id)
    assert ("run_completed", None) in rows and len([u for u in rows if u[0] == "model_usage"]) == 3


# --- ownership, cancellation and liveness (A-DX-4..8, S-DX-1/2, A-TL-6) ----------


def test_heartbeat_cannot_revive_a_released_lease(created):
    """A-DX-5: a renewal racing a graceful handoff extended the lease again."""
    from worker.engine.run_store import renew_lease

    run_id = _make_run(created)
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        assert renew_lease(SessionLocal, lease)
        assert store.release_for_handoff(lease)
        assert not renew_lease(SessionLocal, lease)  # expired: stays released
        assert RunStore(db).acquire(run_id, "B", 30) is not None


def test_heartbeat_reports_cancellation_to_running_nodes(created):
    """A-DX-4: the renewal reports a pending cancel so in-flight nodes stop at
    their next model/tool call instead of finishing (and paying for) the step."""
    from worker.engine.run_store import renew_lease

    run_id = _make_run(created)
    with SessionLocal() as db:
        lease = RunStore(db).acquire(run_id, "A", 30)
        assert renew_lease(SessionLocal, lease) and not lease.halt.is_set()
        db.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                   {"id": run_id})
        db.commit()
        assert renew_lease(SessionLocal, lease) and lease.halt.is_set()


def test_cancel_during_a_retrying_node_stops_further_provider_calls(r, stream, settings, created, monkeypatch):
    """A-DX-4 end to end: a node that keeps failing and retrying used to retry
    (and reserve budget) until its retries ran out before the cancel was seen."""
    from worker.ai.providers.base import ModelProviderError

    graph = {
        "nodes": [{"id": "in", "type": "input", "config": {}},
                  {"id": "slow", "type": "agent", "config": {"modelPolicy": "cheap", "prompt": "slow",
                                                             "maxRetries": 5}},
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "slow"}, {"id": "2", "source": "slow", "target": "out"}],
    }
    run_id = _make_run(created, graph)
    attempts: list[float] = []

    class Failing(MockModelProvider):
        def generate(self, **kw):
            attempts.append(1)
            if len(attempts) == 1:  # the user cancels during the first attempt
                with SessionLocal() as db:
                    db.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                               {"id": run_id})
                    db.commit()
            import time as _t
            _t.sleep(0.5)
            raise ModelProviderError("upstream 500")

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Failing())
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    run = _run(run_id)
    assert run.status == "cancelled"
    assert len(attempts) <= 2, f"{len(attempts)} provider calls after cancel (max 6 before the fix)"


def test_events_from_a_worker_that_lost_its_lease_are_suppressed():
    """A-DX-6: a stale owner kept narrating a run another worker now executes."""
    from worker.engine.run_store import Lease
    from worker.engine.trace_emitter import TraceEmitter

    em = TraceEmitter(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    em.lease = Lease(uuid.uuid4(), "A", 1, 1, 30)
    em.emit_node_started("n")
    em.lease.lost.set()
    em.emit_node_completed("n", 5)
    assert [e.event_type for e in em.events] == ["node_started"] and em.dropped == 1


def test_closed_store_refuses_abandoned_threads(created):
    """S-DX-1: node threads abandoned at a deadline must not use the session the
    worker is committing and closing."""
    from worker.engine.run_store import LeaseLostError

    run_id = _make_run(created)
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        store.close()
        with pytest.raises(LeaseLostError, match="closed"):
            store.use(lambda s: s.execute(text("SELECT 1")).scalar())
        with pytest.raises(LeaseLostError):
            store.update_run(lease, store.get_run(run_id) if False else None, error_message="x")


def test_worker_connections_bound_lock_waits():
    """S-DX-2: no unbounded row-lock waits on worker connections."""
    from worker.config import get_settings

    with SessionLocal() as db:
        ms = db.execute(text("SELECT setting FROM pg_settings WHERE name = 'lock_timeout'")).scalar()
        assert int(ms) == get_settings().db_lock_timeout_ms


def test_reused_receipt_flags_changed_input(created):
    """A-TL-6: a succeeded receipt was reused silently even when the input differed."""
    from worker.tools.receipts import invoke_side_effect
    from worker.tools.registry import get_tool

    run_id = _make_run(created)
    tool = get_tool("mock_create_ticket")
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        first = invoke_side_effect(tool, {"title": "one", "severity": "low", "description": ""},
                                   store=store, lease=lease, run_id=str(run_id), node_id="t")
        again = invoke_side_effect(tool, {"title": "two", "severity": "low", "description": ""},
                                   store=store, lease=lease, run_id=str(run_id), node_id="t")
    assert not first.reused and again.reused and again.input_changed
    assert again.result == first.result  # the effect is not repeated


# --- combined failures ----------------------------------------------------------


def test_concurrent_recovery_admits_one_worker(r, stream, settings, created, calls):
    """Two workers race to recover the same orphaned run (duplicate messages)."""
    run_id = _make_run(created)
    with SessionLocal() as db:
        RunStore(db).acquire(run_id, "crashed", 30)
    _expire_lease(run_id)
    w1, w2 = _worker(r, stream, settings, "w1"), _worker(r, stream, settings, "w2")
    w1.queue.publish(_job(run_id))
    w1.queue.publish(_job(run_id))  # sweeper re-publish: a duplicate
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def go(w):
        msgs = w.queue.read(count=1, block_ms=500)
        barrier.wait()
        outcomes.extend(w.handle(m) for m in msgs)

    ts = [threading.Thread(target=go, args=(w,)) for w in (w1, w2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert outcomes.count("recovered") == 1, outcomes  # the other: lease_held / duplicate
    assert _run(run_id).status == "completed" and _run(run_id).attempt_count == 2
    assert sum(calls.values()) == 3  # each step once


def test_cancellation_while_recovering(r, stream, settings, created, calls):
    """The owner died; the user cancelled before anyone recovered the run."""
    run_id = _make_run(created)
    with SessionLocal() as db:
        RunStore(db).acquire(run_id, "crashed", 30)
        db.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                   {"id": run_id})
        db.commit()
    _expire_lease(run_id)
    w = _worker(r, stream, settings, "w")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    assert _run(run_id).status == "cancelled"
    assert sum(calls.values()) == 0  # nothing executed after the cancel


def test_crash_during_checkpoint_persistence(r, stream, settings, created, calls, monkeypatch):
    """Process death inside the checkpoint transaction (before COMMIT): nothing
    of it is visible, the step re-executes once on recovery (at-least-once)."""
    from worker.faults import InjectedCrash

    run_id = _make_run(created)
    original = RunStore.node_finished
    state = {"crashed": False}

    def dying(self, lease, row, **kw):
        if row.node_id == "a1" and not state["crashed"]:
            state["crashed"] = True
            with self._tx():
                self._fence(lease)
                row.status = "completed"  # pending, uncommitted change
                raise InjectedCrash("died before COMMIT")
        return original(self, lease, row, **kw)

    monkeypatch.setattr(RunStore, "node_finished", dying)
    w = _worker(r, stream, settings, "A")
    w.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w.tick(block_ms=200)
    assert _nodes(run_id)["a1"].status == "running"  # the uncommitted completion is gone
    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    assert calls["a0"] == 1 and calls["a1"] == 2 and calls["a2"] == 1


def test_branches_completing_after_lease_loss_are_not_recorded(r, stream, settings, created, monkeypatch):
    """Lease lost while two parallel branches run: their results are rejected,
    their events are not published, and the new owner re-executes them."""
    run_id = _make_run(created, _parallel_graph())
    with SessionLocal() as db:
        db.execute(text("""UPDATE workflow_runs SET run_config_json = '{"max_cost_usd": 1.0, "max_concurrency": 2}' WHERE id = :id"""), {"id": run_id})
        db.commit()
    started, release = threading.Barrier(3), threading.Event()
    stolen = {"done": False}

    class Slow(MockModelProvider):
        def generate(self, **kw):
            if not stolen["done"]:
                started.wait(5)
                release.wait(5)
            return super().generate(**kw)

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Slow())
    leases: list = []
    real_renew = run_store.renew_lease

    def spy(sf, lease):
        leases.append(lease)
        return real_renew(sf, lease)

    import worker.consumer as consumer_mod

    monkeypatch.setattr(consumer_mod, "renew_lease", spy)
    w = _worker(r, stream, settings, "A")
    w.queue.publish(_job(run_id))
    t = threading.Thread(target=lambda: w.tick(block_ms=200))
    t.start()
    started.wait(5)  # both branches are in their provider calls
    _expire_lease(run_id)
    with SessionLocal() as db:
        assert RunStore(db).acquire(run_id, "B", 30) is not None  # takeover
    stolen["done"] = True
    # Boundary (documented): suppression starts once A *knows* it lost the
    # lease -- at its next heartbeat (<= heartbeat interval) or fenced write.
    for _ in range(100):
        if leases and leases[0].lost.is_set():
            break
        __import__("time").sleep(0.05)
    assert leases and leases[0].lost.is_set()
    release.set()
    t.join(10)
    nodes = _nodes(run_id)
    assert all(n.status != "completed" for n in nodes.values()), {k: v.status for k, v in nodes.items()}
    assert _run(run_id).status == "running" and _run(run_id).lease_owner == "B"
    events = [__import__("json").loads(e) for e in r.lrange(f"run:{run_id}:events", 0, -1)]
    leaked = [(e["event_type"], e["node_id"], e["metadata_json"].get("seq")) for e in events if e["event_type"] in ("node_completed", "model_completed") and e["node_id"] in ("a", "b")]
    assert not leaked, ([(e["event_type"], e["node_id"]) for e in events], leaked)
    r.delete(f"run:{run_id}:events")


def test_recovery_uses_the_pinned_version_after_an_edit(r, stream, settings, created, calls):
    """A user saves a new version while the run is mid-flight; recovery must
    finish the version the run started with."""
    from worker.models import Workflow, WorkflowVersion

    from .durable_support import _crash, _graph

    run_id = _make_run(created)
    w = _worker(r, stream, settings, "A")
    w.queue.publish(_job(run_id))
    _crash(w, "after_checkpoint")  # a0 done
    with SessionLocal() as db:
        run = db.get(__import__("worker.models", fromlist=["WorkflowRun"]).WorkflowRun, run_id)
        v2 = WorkflowVersion(workflow_id=run.workflow_id, version_number=2, graph_json=_graph(1))
        db.add(v2)
        db.flush()
        db.get(Workflow, run.workflow_id).current_version_id = v2.id
        pinned = run.workflow_version_id
        db.commit()
    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert run.status == "completed" and run.workflow_version_id == pinned
    assert set(calls) == {"a0", "a1", "a2"}  # the 3-step v1 graph, not v2's single step


# --- Phase 26: a heartbeat tick between finish() and the terminal event ----------


def test_heartbeat_after_finish_does_not_mark_the_lease_lost(created):
    """A renewal refused because the run already ended under this lease is not
    a lost lease; a takeover or dead-lettering still is (negative controls)."""
    from worker.consumer import Heartbeat

    def hb(lease):
        return Heartbeat(lease, session_factory=SessionLocal, queue=None, msg_id=None, interval=60)

    run_id = _make_run(created)
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        assert hb(lease).tick() and not lease.lost.is_set()
        store.finish(lease, db.get(run_store.WorkflowRun, run_id), "completed")
        assert hb(lease).tick() is False  # the heartbeat stops...
        assert not lease.lost.is_set() and not lease.halt.is_set()  # ...without claiming a lost lease

    stolen = _make_run(created)
    with SessionLocal() as db:
        lease_a = RunStore(db).acquire(stolen, "A", 30)
        _expire_lease(stolen)
        lease_b = RunStore(db).acquire(stolen, "B", 30)
        assert lease_b is not None
        assert hb(lease_a).tick() is False and lease_a.lost.is_set()

    dead = _make_run(created)
    with SessionLocal() as db:
        lease_d = RunStore(db).acquire(dead, "A", 30)
        _expire_lease(dead)
        db.execute(text("UPDATE workflow_runs SET status = 'dead_lettered' WHERE id = :id"), {"id": dead})
        db.commit()
        assert hb(lease_d).tick() is False and lease_d.lost.is_set()


def test_run_completed_is_emitted_when_a_heartbeat_ticks_right_after_finish(
    r, stream, settings, created, calls, monkeypatch
):
    """The clean-install check logged "lease renewal refused; lease lost" for a
    run that had just completed: the tick landed after finish() committed and
    before emit_run_completed(), and a lost lease suppresses trace events. Force
    that interleaving deterministically."""
    import json

    from worker.consumer import Heartbeat

    original = RunStore.finish

    def finish_then_tick(self, lease, run, status, **kw):
        original(self, lease, run, status, **kw)
        Heartbeat(lease, session_factory=SessionLocal, queue=None, msg_id=None, interval=60).tick()

    monkeypatch.setattr(RunStore, "finish", finish_then_tick)
    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    assert _run(run_id).status == "completed"
    events = [json.loads(e)["event_type"] for e in r.lrange(f"run:{run_id}:events", 0, -1)]
    r.delete(f"run:{run_id}:events")
    assert events and events[-1] == "run_completed", events
