"""Idempotent side effects and safe recovery (runtime upgrade phase 3).

Integration tests on real Redis + Postgres. ``mock_create_ticket`` is
transactional (effect + receipt commit atomically); ``mock_send_notification``
is a non-idempotent external system that needs manual reconciliation.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select, text

from worker.db import SessionLocal
from worker.engine.errors import ReconciliationRequiredError
from worker.engine.run_store import LeaseLostError, RunStore
from worker.faults import InjectedCrash
from worker.models import MockNotification, MockTicket, ToolReceipt
from worker.tools import side_effects
from worker.tools.receipts import idempotency_key, invoke_side_effect
from worker.tools.registry import get_tool

from .durable_support import (
    _crash,
    _expire_lease,
    _job,
    _make_run,
    _nodes,
    _pending,
    _recover,
    _run,
    _worker,
)


def _incident_graph(notify: dict[str, Any] | None = None) -> dict[str, Any]:
    nodes = [
        {"id": "in", "type": "input", "config": {}},
        {
            "id": "ticket",
            "type": "tool",
            "config": {
                "toolName": "mock_create_ticket",
                "title": "Incident: {{incident}}",
                "severity": "high",
                "description": "{{incident}}",
            },
        },
    ]
    edges = [{"id": "e1", "source": "in", "target": "ticket"}]
    last = "ticket"
    if notify is not None:
        nodes.append({
            "id": "notify",
            "type": "tool",
            "config": {
                "toolName": "mock_send_notification",
                "recipient": "oncall@example.com",
                "message": "Ticket {{result.ticket_id}} opened",
                **notify,
            },
        })
        edges.append({"id": "e2", "source": "ticket", "target": "notify"})
        last = "notify"
    nodes.append({"id": "out", "type": "output", "config": {}})
    edges.append({"id": "eo", "source": last, "target": "out"})
    return {"nodes": nodes, "edges": edges}


def _make_incident_run(created, notify=None) -> uuid.UUID:
    run_id = _make_run(created, _incident_graph(notify))
    with SessionLocal() as db:
        db.execute(
            text("UPDATE workflow_runs SET input_json = :i WHERE id = :id"),
            {"i": '{"incident": "checkout API 500s"}', "id": run_id},
        )
        db.commit()
    return run_id


def _count(model, run_id) -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model).where(model.run_id == run_id))


def _receipts(run_id) -> dict[str, ToolReceipt]:
    with SessionLocal() as db:
        rows = db.scalars(select(ToolReceipt).where(ToolReceipt.run_id == run_id)).all()
        return {r.node_id: r for r in rows}


def _resolve(run_id, node_id, outcome: str, result: dict | None = None) -> None:
    """What POST /runs/{id}/tool-receipts/{rid}/resolve + /resume do."""
    with SessionLocal() as db:
        rec = db.scalar(
            select(ToolReceipt).where(ToolReceipt.run_id == run_id, ToolReceipt.node_id == node_id)
        )
        rec.reconciliation_state = "resolved"
        rec.resolution = outcome
        rec.state = "succeeded" if outcome == "succeeded" else "failed"
        if result is not None:
            rec.result_json = result
        db.execute(
            text("UPDATE workflow_runs SET status='queued', dispatched_at=NULL WHERE id=:id"),
            {"id": run_id},
        )
        db.commit()


# --- transactional tool: exactly-once effect -------------------------------------


def test_ticket_created_once_with_receipt(r, stream, settings, created):
    run_id = _make_incident_run(created)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    run = _run(run_id)
    assert run.status == "completed"
    assert _count(MockTicket, run_id) == 1
    rec = _receipts(run_id)["ticket"]
    assert rec.state == "succeeded"
    assert rec.idempotency_key == idempotency_key(str(run_id), "ticket")
    with SessionLocal() as db:
        ticket = db.scalar(select(MockTicket).where(MockTicket.run_id == run_id))
    assert ticket.title == "Incident: checkout API 500s"  # template rendered
    assert ticket.idempotency_key == rec.idempotency_key  # key propagated to target


def test_crash_after_effect_before_checkpoint_does_not_duplicate(r, stream, settings, created):
    """The ticket committed with its receipt, then the worker died before the
    step checkpoint. Recovery re-runs the step, finds the receipt, reuses it."""
    run_id = _make_incident_run(created)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    _crash(w1, "after_node_execute", skip=1)  # in(0), ticket(1)
    assert _count(MockTicket, run_id) == 1
    assert _nodes(run_id)["ticket"].status == "running"

    w2 = _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    assert _count(MockTicket, run_id) == 1  # no duplicate side effect
    assert _nodes(run_id)["ticket"].attempt_count == 2
    rec = _receipts(run_id)["ticket"]
    assert rec.state == "succeeded"
    assert w2.stats["recovered"] == 1


def test_crash_inside_transaction_leaves_no_effect(r, stream, settings, created, monkeypatch):
    """Death before commit rolls back ticket AND receipt; recovery creates one."""
    run_id = _make_incident_run(created)
    original = side_effects.MockCreateTicketTool.execute_effect

    def dying(self, data, ctx):
        original(self, data, ctx)  # ticket row written in the open transaction...
        raise InjectedCrash("died before commit")

    monkeypatch.setattr(side_effects.MockCreateTicketTool, "execute_effect", dying)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w1.tick(block_ms=200)
    assert _count(MockTicket, run_id) == 0
    assert _receipts(run_id) == {}

    monkeypatch.setattr(side_effects.MockCreateTicketTool, "execute_effect", original)
    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    assert _count(MockTicket, run_id) == 1


def test_concurrent_invocations_execute_once(created):
    """Two executors racing on one logical invocation: one effect, one reuse."""
    run_id = _make_run(created)
    tool = get_tool("mock_create_ticket")
    with SessionLocal() as db:
        lease = RunStore(db).acquire(run_id, "A", 30)
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def go() -> None:
        with SessionLocal() as db:
            store = RunStore(db)
            barrier.wait()
            g = invoke_side_effect(
                tool, {"title": "race", "severity": "low", "description": ""},
                store=store, lease=lease, run_id=str(run_id), node_id="t",
            )
            results.append(g.reused)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [False, True]
    assert _count(MockTicket, run_id) == 1


def test_stale_worker_cannot_perform_transactional_effect(created):
    run_id = _make_run(created)
    tool = get_tool("mock_create_ticket")
    with SessionLocal() as db_a, SessionLocal() as db_b:
        lease_a = RunStore(db_a).acquire(run_id, "A", 30)
        _expire_lease(run_id)
        assert RunStore(db_b).acquire(run_id, "B", 30) is not None
        with pytest.raises(LeaseLostError):
            invoke_side_effect(
                tool, {"title": "stale", "severity": "low", "description": ""},
                store=RunStore(db_a), lease=lease_a, run_id=str(run_id), node_id="t",
            )
    assert _count(MockTicket, run_id) == 0


# --- non-idempotent external tool: reconciliation ----------------------------------


def test_lost_response_requires_reconciliation_then_resumes(r, stream, settings, created):
    run_id = _make_incident_run(created, notify={"simulate": "lost_response"})
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)

    run = _run(run_id)
    assert run.status == "needs_reconciliation"
    assert run.termination_reason == "needs_reconciliation"
    assert _pending(r, stream, settings) == 0  # paused runs are acknowledged
    rec = _receipts(run_id)["notify"]
    assert rec.state == "unknown" and rec.reconciliation_state == "required"
    assert _count(MockNotification, run_id) == 1  # it WAS sent
    assert _nodes(run_id)["notify"].status == "needs_reconciliation"

    # Operator confirms the notification went out; the run resumes.
    _resolve(run_id, "notify", "succeeded", {"notification_id": "confirmed", "recipient": "oncall@example.com"})
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    run = _run(run_id)
    assert run.status == "completed"
    assert _count(MockNotification, run_id) == 1  # not sent twice
    assert _count(MockTicket, run_id) == 1  # ticket checkpoint reused


def test_crash_mid_call_is_not_blindly_retried(r, stream, settings, created, monkeypatch):
    run_id = _make_incident_run(created, notify={})
    original = side_effects.MockSendNotificationTool.execute_effect

    def send_then_die(self, data, ctx):
        original(self, data, ctx)
        raise InjectedCrash("died after send, before recording the receipt")

    monkeypatch.setattr(side_effects.MockSendNotificationTool, "execute_effect", send_then_die)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w1.tick(block_ms=200)
    assert _receipts(run_id)["notify"].state == "started"

    monkeypatch.setattr(side_effects.MockSendNotificationTool, "execute_effect", original)
    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "needs_reconciliation"
    assert _count(MockNotification, run_id) == 1  # recovery did NOT resend
    assert _receipts(run_id)["notify"].reconciliation_state == "required"


def test_resolved_as_failed_allows_execution(r, stream, settings, created, monkeypatch):
    run_id = _make_incident_run(created, notify={})

    def die_before_send(self, data, ctx):
        raise InjectedCrash("died before send")

    original = side_effects.MockSendNotificationTool.execute_effect
    monkeypatch.setattr(side_effects.MockSendNotificationTool, "execute_effect", die_before_send)
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w1.tick(block_ms=200)
    monkeypatch.setattr(side_effects.MockSendNotificationTool, "execute_effect", original)
    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "needs_reconciliation"
    assert _count(MockNotification, run_id) == 0

    # Operator checks the target, confirms nothing was sent, resolves "failed".
    _resolve(run_id, "notify", "failed")
    w2 = _worker(r, stream, settings, "worker-C")
    w2.queue.publish(_job(run_id))
    w2.tick(block_ms=200)
    assert _run(run_id).status == "completed"
    assert _count(MockNotification, run_id) == 1


def test_transient_failure_is_retried_without_side_effect(r, stream, settings, created):
    run_id = _make_incident_run(created, notify={"simulate": "transient_failure", "maxRetries": 2})
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    run = _run(run_id)
    assert run.status == "failed"
    rec = _receipts(run_id)["notify"]
    assert rec.state == "failed"
    assert [a["status"] for a in rec.attempts_json].count("failed") == 3
    assert _count(MockNotification, run_id) == 0


def test_changed_input_with_unknown_outcome_requires_reconciliation(created):
    run_id = _make_run(created)
    tool = get_tool("mock_send_notification")
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        key = idempotency_key(str(run_id), "n")
        db.add(ToolReceipt(
            idempotency_key=key, run_id=run_id, node_id="n", invocation_id=key,
            tool_name=tool.name, input_fingerprint="0" * 64, state="started",
            attempts_json=[], reconciliation_state="not_required",
        ))
        db.commit()
        with pytest.raises(ReconciliationRequiredError, match="input changed"):
            invoke_side_effect(
                tool, {"recipient": "a@b.co", "message": "hi", "simulate": "none"},
                store=store, lease=lease, run_id=str(run_id), node_id="n",
            )
    assert _count(MockNotification, run_id) == 0


def test_invalid_tool_input_creates_no_receipt(r, stream, settings, created):
    graph = _incident_graph()
    graph["nodes"][1]["config"]["severity"] = "catastrophic"  # not in the enum
    run_id = _make_run(created, graph)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    assert _run(run_id).status == "failed"
    assert _receipts(run_id) == {}
    assert _count(MockTicket, run_id) == 0


def test_effect_with_invalid_response_is_never_resent(created, monkeypatch):
    """Audit A-TL-1: the external call returned (effect happened) but its response
    failed the output schema. That used to be recorded as state=failed ("definitely
    no effect"), so recovery re-sent the notification."""
    from worker.tools.base import ToolExecutionError

    run_id = _make_run(created)
    tool = get_tool("mock_send_notification")
    original = type(tool).execute_effect

    def malformed(self, tool_input, ctx):
        original(self, tool_input, ctx)  # the notification IS sent
        return {"unexpected": "shape"}

    monkeypatch.setattr(type(tool), "execute_effect", malformed)
    args = {"recipient": "a@b.co", "message": "hi", "simulate": "none"}
    with SessionLocal() as db:
        store = RunStore(db)
        lease = store.acquire(run_id, "A", 30)
        for _ in range(2):  # first attempt, then a retry / recovery of the same invocation
            with pytest.raises(ToolExecutionError, match="invalid output"):
                invoke_side_effect(tool, args, store=store, lease=lease, run_id=str(run_id), node_id="n")
    assert _count(MockNotification, run_id) == 1
    assert _receipts(run_id)["n"].state == "succeeded"
