"""Cancellation-aware provider and tool execution (Phase 17).

Before Phase 17 an in-flight model call could not be interrupted: on timeout or
cancellation the attempt thread was abandoned and kept running (the provider
kept generating), and a transactional side effect that timed out could still
commit after its node had failed (audit A-TL-4).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import func, select, text

from worker.ai.providers.mock_provider import MockModelProvider
from worker.ai.providers.ollama_provider import OllamaProvider
from worker.db import SessionLocal
from worker.engine.budget import BudgetLedger
from worker.engine.call_scope import AbandonedCalls, CallAbortedError, current_scope
from worker.engine.errors import RunCancelledError
from worker.engine.metering import metered_generate
from worker.engine.nodes import agent_node
from worker.engine.retry_manager import (
    OperationCancelledError,
    OperationTimeoutError,
    RetryManager,
    RetryPolicy,
)
from worker.models import MockTicket, ToolReceipt

from .durable_support import _job, _make_run, _run, _worker


def _abortable(seconds: float, ended: list[str]):
    """An operation that blocks like network I/O and honours its CallScope."""

    def op() -> str:
        stop = threading.Event()
        unregister = current_scope().on_abort(stop.set)
        try:
            if stop.wait(seconds):
                ended.append("aborted")
                raise CallAbortedError(current_scope().reason or "aborted")
            ended.append("finished")
            return "done"
        finally:
            unregister()

    return op


# --- RetryManager ---------------------------------------------------------------------


def test_cancel_aborts_an_in_flight_attempt_promptly():
    cancel, ended = threading.Event(), []
    rm = RetryManager(RetryPolicy(max_retries=3, timeout_ms=30_000), cancel_event=cancel)
    threading.Timer(0.2, cancel.set).start()
    before = AbandonedCalls.count
    start = time.monotonic()
    with pytest.raises(OperationCancelledError):
        rm.run(_abortable(10, ended))
    assert time.monotonic() - start < 1.0
    assert ended == ["aborted"]  # the attempt thread ended; nothing was abandoned
    assert AbandonedCalls.count == before
    assert isinstance(OperationCancelledError("x"), RunCancelledError)


def test_timeout_aborts_the_attempt_instead_of_abandoning_it():
    ended: list[str] = []
    rm = RetryManager(RetryPolicy(max_retries=0, timeout_ms=200))
    before = AbandonedCalls.count
    with pytest.raises(OperationTimeoutError):
        rm.run(_abortable(10, ended))
    assert ended == ["aborted"] and AbandonedCalls.count == before


def test_an_attempt_that_ignores_the_abort_is_counted_as_abandoned():
    rm = RetryManager(RetryPolicy(max_retries=0, timeout_ms=100), abort_grace_s=0.1)
    before = AbandonedCalls.count
    with pytest.raises(OperationTimeoutError):
        rm.run(lambda: time.sleep(1.0))
    assert AbandonedCalls.count == before + 1


def test_cancel_interrupts_a_retry_backoff_wait():
    cancel = threading.Event()
    calls: list[int] = []

    def failing() -> None:
        calls.append(1)
        raise RuntimeError("transient")

    rm = RetryManager(RetryPolicy(max_retries=3, timeout_ms=5000, initial_backoff_ms=5000, jitter_ms=0),
                      cancel_event=cancel)
    threading.Timer(0.2, cancel.set).start()
    start = time.monotonic()
    with pytest.raises(OperationCancelledError):
        rm.run(failing)
    assert time.monotonic() - start < 1.0 and calls == [1]


# --- providers ------------------------------------------------------------------------


class _SlowOllama(BaseHTTPRequestHandler):
    """Fake Ollama that takes 10 s to answer /api/chat (non-streaming: headers
    are only sent at the end, as with the real server)."""

    disconnected = threading.Event()

    def log_message(self, *a):  # silence
        pass

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.connection.settimeout(0.05)
        for _ in range(200):
            try:
                if self.connection.recv(1, 0x2) == b"":  # MSG_PEEK: b"" = client closed
                    type(self).disconnected.set()
                    return
            except TimeoutError:
                pass
            except OSError:
                type(self).disconnected.set()
                return
        body = json.dumps({"message": {"content": "late"}, "done": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def slow_ollama():
    _SlowOllama.disconnected.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _SlowOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_cancelling_an_ollama_call_closes_the_connection(slow_ollama):
    provider = OllamaProvider(slow_ollama, timeout_s=60)
    cancel = threading.Event()
    rm = RetryManager(RetryPolicy(max_retries=0, timeout_ms=60_000), cancel_event=cancel)
    threading.Timer(0.3, cancel.set).start()
    before = AbandonedCalls.count
    start = time.monotonic()
    with pytest.raises(OperationCancelledError):
        rm.run(lambda: provider.generate(model="m", messages=[{"role": "user", "content": "x"}]))
    assert time.monotonic() - start < 1.5
    assert _SlowOllama.disconnected.wait(2), "server never saw the client disconnect"
    assert AbandonedCalls.count == before


def test_an_aborted_model_call_is_charged_conservatively():
    ledger = BudgetLedger()
    provider = MockModelProvider(delay_ms=10_000)
    cancel = threading.Event()
    rm = RetryManager(RetryPolicy(max_retries=0, timeout_ms=60_000), cancel_event=cancel)
    threading.Timer(0.2, cancel.set).start()
    with pytest.raises(OperationCancelledError):
        rm.run(lambda: metered_generate(ledger, provider, model="mock-cheap", messages=[
            {"role": "user", "content": "hello"}], temperature=0, max_tokens=100,
            node_id="n", label="primary"))
    snap = ledger.snapshot()
    assert snap.reserved_tokens == 0             # settled, not left outstanding
    assert snap.consumed_tokens > 0              # charged in full, not released


# --- end to end -----------------------------------------------------------------------


def test_user_cancel_interrupts_a_long_model_call(r, stream, settings, created, monkeypatch):
    """The heartbeat sees the cancel request and aborts the call in flight: the
    run ends long before the 20 s model call would have returned."""
    graph = {
        "nodes": [{"id": "in", "type": "input", "config": {}},
                  {"id": "slow", "type": "agent", "config": {"modelPolicy": "cheap", "prompt": "slow",
                                                             "maxRetries": 0, "timeoutMs": 60_000}},
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "slow"}, {"id": "2", "source": "slow", "target": "out"}],
    }
    run_id = _make_run(created, graph)
    outcome: list[str] = []

    class Slow(MockModelProvider):
        def generate(self, **kw):
            try:
                return super().generate(**kw)
            except CallAbortedError:
                outcome.append("aborted")
                raise

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Slow(delay_ms=20_000))

    def cancel_soon() -> None:
        time.sleep(0.5)
        with SessionLocal() as db:
            db.execute(text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                       {"id": run_id})
            db.commit()

    threading.Thread(target=cancel_soon).start()
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    start = time.monotonic()
    w.tick(block_ms=200)
    elapsed = time.monotonic() - start
    run = _run(run_id)
    assert run.status == "cancelled"
    assert elapsed < 5, f"run took {elapsed:.1f}s to stop (the call lasts 20 s)"
    # The call itself stopped; before Phase 17 it ran on in an abandoned thread.
    assert outcome == ["aborted"]


def test_transactional_side_effect_timeout_cannot_commit_later(r, stream, settings, created, monkeypatch):
    """Audit A-TL-4: slow work inside the ticket transaction. Before Phase 17 the
    node failed at the thread timeout while the abandoned transaction ran on
    and then committed the ticket (and a 'succeeded' receipt) for a failed
    node. Now the statement is cancelled inside Postgres and rolls back."""
    from worker.tools.side_effects import MockCreateTicketTool

    real = MockCreateTicketTool.execute_effect

    def slow_effect(self, input_data, ctx):
        ctx.transaction.execute(text("SELECT pg_sleep(1.0)"))  # slow downstream work
        return real(self, input_data, ctx)

    monkeypatch.setattr(MockCreateTicketTool, "timeout_ms", 300)
    monkeypatch.setattr(MockCreateTicketTool, "execute_effect", slow_effect)
    graph = {
        "nodes": [{"id": "in", "type": "input", "config": {}},
                  {"id": "t", "type": "tool", "config": {"toolName": "mock_create_ticket", "title": "x",
                                                         "severity": "low", "maxRetries": 0}},
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "t"}, {"id": "2", "source": "t", "target": "out"}],
    }
    run_id = _make_run(created, graph)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    run = _run(run_id)
    assert run.status == "failed" and "no effect" in (run.error_message or "")
    time.sleep(1.5)  # an abandoned transaction would have committed by now
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(MockTicket).where(MockTicket.run_id == run_id)) == 0
        states = db.scalars(select(ToolReceipt.state).where(ToolReceipt.run_id == run_id)).all()
        assert "succeeded" not in states


def test_side_effect_in_flight_is_not_interrupted_when_a_sibling_fails(r, stream, settings, created, monkeypatch):
    """Model calls are aborted on cancel; an external side effect is not. Cutting
    it off would leave its outcome unknown. It finishes and records what
    happened, so recovery or replay never has to guess."""
    from worker.tools.side_effects import MockSendNotificationTool

    real = MockSendNotificationTool.execute_effect

    def slow_send(self, input_data, ctx):
        time.sleep(0.6)  # slow external service
        return real(self, input_data, ctx)

    monkeypatch.setattr(MockSendNotificationTool, "execute_effect", slow_send)
    graph = {
        "nodes": [{"id": "in", "type": "input", "config": {}},
                  {"id": "notify", "type": "tool", "config": {"toolName": "mock_send_notification",
                                                              "recipient": "ops@example.com",
                                                              "message": "deploy started", "maxRetries": 0}},
                  {"id": "bad", "type": "agent", "config": {"modelPolicy": "cheap", "prompt": "x",
                                                            "maxRetries": 0, "forceFailure": True}},
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "notify"}, {"id": "2", "source": "in", "target": "bad"},
                  {"id": "3", "source": "notify", "target": "out"}, {"id": "4", "source": "bad", "target": "out"}],
    }
    run_id = _make_run(created, graph)
    w = _worker(r, stream, settings, "worker-A")
    w.queue.publish(_job(run_id))
    w.tick(block_ms=200)
    assert _run(run_id).status == "failed"
    with SessionLocal() as db:
        states = db.scalars(select(ToolReceipt.state).where(ToolReceipt.run_id == run_id)).all()
    assert states == ["succeeded"], states  # recorded, not "started"/"unknown"
