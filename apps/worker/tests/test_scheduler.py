"""Parallel DAG scheduling, concurrency limits, failure/cancel propagation, back-pressure."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from worker.ai import limits
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import get_settings
from worker.engine import orchestrator
from worker.engine.nodes import agent_node
from worker.engine.trace_emitter import TraceEmitter


class Tracker:
    """Provider factory recording concurrency and per-node behavior."""

    def __init__(self, delay_ms: int = 0, **behaviors: dict[str, Any]) -> None:
        self.delay_ms = delay_ms
        self.behaviors = behaviors  # node prompt -> {"delay_ms", "force_failure", ...}
        self.active = 0
        self.peak = 0
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def factory(self, settings=None):
        tracker = self

        class P(MockModelProvider):
            kind = "mock"

            def generate(self, *, model, messages, temperature=0.2, max_tokens=512):
                node = messages[0]["content"]
                b = tracker.behaviors.get(node, {})
                with tracker._lock:
                    tracker.active += 1
                    tracker.peak = max(tracker.peak, tracker.active)
                    tracker.calls.append(node)
                try:
                    time.sleep(b.get("delay_ms", tracker.delay_ms) / 1000)
                    if b.get("force_failure"):
                        from worker.ai.providers.base import ModelProviderError

                        raise ModelProviderError(f"{node} failed")
                    return MockModelProvider.generate(
                        self, model=model, messages=messages,
                        temperature=temperature, max_tokens=max_tokens,
                    )
                finally:
                    with tracker._lock:
                        tracker.active -= 1

        return P()


def _use(monkeypatch, tracker: Tracker) -> None:
    monkeypatch.setattr(agent_node, "get_provider", tracker.factory)


def _agent(nid: str, **cfg) -> dict[str, Any]:
    return {"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid, "maxRetries": 0, **cfg}}


def _fan_out(n: int) -> dict[str, Any]:
    nodes = [{"id": "in", "type": "input", "config": {}}]
    edges = []
    for i in range(n):
        nodes.append(_agent(f"b{i}"))
        edges.append({"id": f"i{i}", "source": "in", "target": f"b{i}"})
        edges.append({"id": f"o{i}", "source": f"b{i}", "target": "out"})
    nodes.append({"id": "out", "type": "output", "config": {}})
    return {"nodes": nodes, "edges": edges}


def _diamond() -> dict[str, Any]:
    return {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            _agent("a"),
            _agent("b"),
            _agent("c"),
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [
            {"id": "1", "source": "in", "target": "a"},
            {"id": "2", "source": "in", "target": "b"},
            {"id": "3", "source": "a", "target": "c"},
            {"id": "4", "source": "b", "target": "c"},
            {"id": "5", "source": "c", "target": "out"},
        ],
    }


def _run(db, make_run, graph, rc: dict[str, Any] | None = None):
    run = make_run(graph, input_json={"query": "go"})
    emitter = TraceEmitter.from_run(run)
    started = time.monotonic()
    orchestrator.execute_run(db, run, {"max_cost_usd": 1.0, **(rc or {})}, emitter=emitter)
    return run, emitter, time.monotonic() - started


def _seq(emitter, event_type: str, node_id: str) -> int:
    for e in emitter.events:
        if e.event_type == event_type and e.node_id == node_id:
            return e.metadata_json["seq"]
    raise AssertionError(f"no {event_type} for {node_id}")


# --- correctness ------------------------------------------------------------------


def test_diamond_fan_in_waits_for_all_dependencies(db_session: Session, make_run, monkeypatch):
    tracker = Tracker(a={"delay_ms": 150}, b={"delay_ms": 50})
    _use(monkeypatch, tracker)
    run, emitter, _ = _run(db_session, make_run, _diamond())
    assert run.status == "completed"
    c_start = _seq(emitter, "node_started", "c")
    assert c_start > _seq(emitter, "node_completed", "a")
    assert c_start > _seq(emitter, "node_completed", "b")
    # a and b overlapped: b started before a completed.
    assert _seq(emitter, "node_started", "b") < _seq(emitter, "node_completed", "a")
    # Fan-in input is keyed by predecessor (deterministic).
    c_input = next(e for e in emitter.events if e.event_type == "model_called" and e.node_id == "c")
    assert c_input is not None
    assert tracker.calls.count("c") == 1


def test_trace_sequence_numbers_are_unique_and_ordered(db_session: Session, make_run, monkeypatch):
    _use(monkeypatch, Tracker(delay_ms=20))
    _, emitter, _ = _run(db_session, make_run, _fan_out(4))
    seqs = [e.metadata_json["seq"] for e in emitter.events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


def test_parallel_execution_reduces_wall_clock(db_session: Session, make_run, monkeypatch):
    """4 independent 300 ms branches: concurrency 4 vs 1 (controlled mock latency)."""
    _use(monkeypatch, Tracker(delay_ms=300))
    _, _, sequential = _run(db_session, make_run, _fan_out(4), {"max_concurrency": 1})
    _, _, parallel = _run(db_session, make_run, _fan_out(4), {"max_concurrency": 4})
    assert sequential >= 1.2
    assert parallel < sequential * 0.5


def test_per_run_concurrency_limit_is_respected(db_session: Session, make_run, monkeypatch):
    tracker = Tracker(delay_ms=120)
    _use(monkeypatch, tracker)
    run, _, _ = _run(db_session, make_run, _fan_out(6), {"max_concurrency": 2})
    assert run.status == "completed"
    assert tracker.peak == 2


def test_provider_slot_limit_caps_calls_across_branches(db_session: Session, make_run, monkeypatch):
    tracker = Tracker(delay_ms=100)
    _use(monkeypatch, tracker)
    limits.reset_for_tests()
    s = get_settings()
    monkeypatch.setattr(s, "default_provider_max_concurrency", 1)
    try:
        run, _, _ = _run(db_session, make_run, _fan_out(4), {"max_concurrency": 4})
    finally:
        limits.reset_for_tests()
    assert run.status == "completed"
    assert tracker.peak == 1  # provider-level back-pressure, not run-level


# --- failure, cancellation, deadlines -------------------------------------------------


def test_branch_failure_cancels_unstarted_work(db_session: Session, make_run, monkeypatch):
    tracker = Tracker(b0={"delay_ms": 2000}, b1={"force_failure": True, "delay_ms": 20})
    _use(monkeypatch, tracker)
    run, emitter, elapsed = _run(db_session, make_run, _fan_out(4), {"max_concurrency": 2})
    assert run.status == "failed"
    assert run.termination_reason == "node_failed"
    started = {e.node_id for e in emitter.events if e.event_type == "node_started"}
    assert "b2" not in started and "b3" not in started  # never started after the failure
    assert "out" not in started
    # Phase 17: the in-flight sibling's model call is aborted rather than left
    # to finish for a run that has already failed. (Side effects in flight are
    # not interrupted: test_cancellation.py.)
    b0 = [e for e in emitter.events if e.node_id == "b0" and e.event_type in ("node_completed", "node_failed")]
    assert [e.event_type for e in b0] == ["node_failed"] and "cancelled" in (b0[0].error_message or "")
    assert elapsed < 1.5, f"run waited {elapsed:.2f}s for a sibling of a failed run"
    assert "b1" in (run.error_message or "")  # the failure is attributed to b1


def test_user_cancellation_stops_the_run(db_session: Session, make_run, monkeypatch):
    tracker = Tracker(delay_ms=150)
    _use(monkeypatch, tracker)
    run = make_run(_fan_out(4), input_json={"query": "go"})
    original = orchestrator.RunStore.node_finished

    def finished_then_cancel(self, lease, row, **kw):
        original(self, lease, row, **kw)
        if row.node_id == "b0":
            self.db.execute(
                text("UPDATE workflow_runs SET cancel_requested_at = clock_timestamp() WHERE id = :id"),
                {"id": run.id},
            )

    monkeypatch.setattr(orchestrator.RunStore, "node_finished", finished_then_cancel)
    from worker.engine.trace_emitter import TraceEmitter

    emitter = TraceEmitter.from_run(run)
    orchestrator.execute_run(db_session, run, {"max_cost_usd": 1.0, "max_concurrency": 1}, emitter)
    assert run.status == "cancelled"
    assert run.termination_reason == "cancelled"
    # Cancellation is reported as its own terminal event, not as run_failed.
    terminal = [e.event_type for e in emitter.events if e.event_type.startswith("run_")]
    assert terminal[-1] == "run_cancelled" and "run_failed" not in terminal
    assert tracker.calls == ["b0"]


def test_deadline_stops_waiting_on_slow_branch(db_session: Session, make_run, monkeypatch):
    _use(monkeypatch, Tracker(b0={"delay_ms": 3000}))
    graph = _fan_out(1)
    graph["nodes"][1]["config"]["timeoutMs"] = 10_000
    run, _, elapsed = _run(db_session, make_run, graph, {"max_runtime_seconds": 1})
    assert run.status == "failed"
    assert run.termination_reason == "max_runtime_exceeded"
    assert elapsed < 2.5


# --- rate limits and retry budgets ----------------------------------------------------


def test_rate_limit_retry_after_is_honored(db_session: Session, make_run, monkeypatch):
    limits.reset_for_tests()
    monkeypatch.setattr(
        agent_node, "get_provider",
        lambda settings=None: MockModelProvider(rate_limit_times=1, retry_after_s=0.3),
    )
    graph = _fan_out(1)
    graph["nodes"][1]["config"]["maxRetries"] = 2
    run, emitter, elapsed = _run(db_session, make_run, graph)
    limits.reset_for_tests()
    assert run.status == "completed"
    retry = next(e for e in emitter.events if e.event_type == "retry_scheduled")
    assert retry.metadata_json["next_delay_ms"] >= 300
    assert elapsed >= 0.3


def test_run_retry_budget_prevents_retry_storms(db_session: Session, make_run, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_retries_per_run", 1)
    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: MockModelProvider())
    graph = _fan_out(3)
    for n in graph["nodes"]:
        if n["type"] == "agent":
            n["config"].update(maxRetries=3, failTimes=1)  # each node fails once
    run, emitter, _ = _run(db_session, make_run, graph, {"max_concurrency": 1})
    assert run.status == "failed"
    assert [e.event_type for e in emitter.events].count("retry_scheduled") == 1
    assert "retry budget" in (run.error_message or "")


def test_global_node_slots_bound_threads(db_session: Session, make_run, monkeypatch):
    """The process-wide node semaphore caps concurrent node threads across runs."""
    tracker = Tracker(delay_ms=100)
    _use(monkeypatch, tracker)
    monkeypatch.setattr(orchestrator, "_NODE_SLOTS", threading.BoundedSemaphore(2))
    run, _, _ = _run(db_session, make_run, _fan_out(5), {"max_concurrency": 5})
    assert run.status == "completed"
    assert tracker.peak <= 2


@pytest.mark.parametrize("concurrency", [1, 4])
def test_outputs_are_deterministic_regardless_of_concurrency(
    db_session: Session, make_run, monkeypatch, concurrency
):
    _use(monkeypatch, Tracker(delay_ms=10))
    run, _, _ = _run(db_session, make_run, _fan_out(3), {"max_concurrency": concurrency})
    assert list(run.output_json.keys()) == ["b0", "b1", "b2"]
