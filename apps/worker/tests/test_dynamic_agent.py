"""Dynamic agent execution: model-selected tool calls in a bounded, durable loop (Phase 16).

Deterministic: the mock provider follows a scripted ``mockPlan`` (one entry per
model call). Real-model behavior is measured separately (evals/agent_probe.py).
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from worker.db import SessionLocal
from worker.engine import orchestrator
from worker.engine.trace_emitter import TraceEmitter
from worker.faults import InjectedCrash
from worker.models import MockTicket

from .durable_support import _job, _make_run, _recover, _run, _worker


def _agent_graph(**cfg: Any) -> dict[str, Any]:
    config = {"modelPolicy": "cheap", "prompt": "agent", "executionMode": "tools", "maxRetries": 0, **cfg}
    return {
        "nodes": [{"id": "in", "type": "input", "config": {}},
                  {"id": "ag", "type": "agent", "config": config},
                  {"id": "out", "type": "output", "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "ag"}, {"id": "2", "source": "ag", "target": "out"}],
    }


def _exec(db: Session, make_run, graph: dict[str, Any], input_json: dict[str, Any] | None = None):
    run = make_run(graph, input_json=input_json or {"question": "go"})
    em = TraceEmitter.from_run(run)
    orchestrator.execute_run(db, run, {"max_cost_usd": 1.0}, emitter=em)
    return run, em


def _types(em, *types: str) -> list:
    return [e for e in em.events if e.event_type in types]


def test_model_selects_tools_then_answers(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["kb_search", "order_lookup"],
        mockPlan=[
            {"tool": "kb_search", "args": {"query": "refund policy annual plans"}},
            {"tools": [{"tool": "order_lookup", "args": {"order_id": "A-1001"}},
                       {"tool": "order_lookup", "args": {"order_id": "A-1003"}}]},
            {"final": "Annual plans: full refund within 30 days. A-1001 shipped; A-1003 delivered."},
        ],
    )
    run, em = _exec(db_session, make_run, graph)
    assert run.status == "completed", run.error_message
    out = run.output_json
    agent = out["agent"]
    assert out["text"].startswith("Annual plans")
    assert agent["iterations"] == 3 and agent["termination"] == "final_answer" and agent["mode"] == "native"
    assert [(c["index"], c["name"], c["status"]) for c in agent["tool_calls"]] == [
        (0, "kb_search", "ok"), (1, "order_lookup", "ok"), (2, "order_lookup", "ok")]
    # Each tool call is traced with its logical call index.
    called = [e.metadata_json["call_index"] for e in _types(em, "tool_called")]
    assert called == [0, 1, 2]
    steps = [e.metadata_json["decision"] for e in _types(em, "agent_step")]
    assert steps == ["tool_calls", "tool_calls", "final"]
    assert len(_types(em, "model_completed")) == 3


def test_unauthorized_tool_is_never_executed_and_repeated_requests_fail(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["calculator"],
        mockPlan=[{"tool": "mock_create_ticket", "args": {"title": "x", "severity": "low"}}] * 4,
    )
    run, em = _exec(db_session, make_run, graph)
    assert run.status == "failed" and run.termination_reason == "agent_policy_violation"
    assert len(_types(em, "tool_request_rejected")) == 3
    assert not _types(em, "tool_called")  # nothing outside the allowlist ran
    assert db_session.scalar(select(func.count()).select_from(MockTicket).where(MockTicket.run_id == run.id)) == 0


def test_invalid_arguments_become_an_observation(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["order_lookup"],
        mockPlan=[{"tool": "order_lookup", "args": {"order_id": "1001"}},  # bad format
                  {"tool": "order_lookup", "args": {"order_id": "A-1002"}},
                  {"final": "A-1002 is processing."}],
    )
    run, _ = _exec(db_session, make_run, graph)
    assert run.status == "completed"
    statuses = [c["status"] for c in run.output_json["agent"]["tool_calls"]]
    assert statuses == ["invalid_arguments", "ok"]


def test_tool_call_limit_forces_a_final_answer(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["calculator"], maxToolCalls=2,
        mockPlan=[{"tool": "calculator", "args": {"expression": f"{i} + 1"}} for i in range(5)],
    )
    run, em = _exec(db_session, make_run, graph)
    assert run.status == "completed"
    agent = run.output_json["agent"]
    assert agent["termination"] == "limit_final_answer"
    assert sum(1 for c in agent["tool_calls"] if c["status"] == "ok") == 2
    forced = _types(em, "agent_step")[-1].metadata_json
    assert forced["decision"] == "final" and forced["forced"] is True


def test_iteration_limit_with_fail_policy_fails_the_run(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["calculator"], maxIterations=2, maxToolCalls=10, onLimit="fail",
        mockPlan=[{"tool": "calculator", "args": {"expression": f"{i} * 2"}} for i in range(5)],
    )
    run, _ = _exec(db_session, make_run, graph)
    assert run.status == "failed" and run.termination_reason == "agent_limit"


def test_duplicate_identical_call_is_not_repeated(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["kb_search"],
        mockPlan=[{"tool": "kb_search", "args": {"query": "password reset"}},
                  {"tool": "kb_search", "args": {"query": "password reset"}},
                  {"final": "Use Forgot password."}],
    )
    run, em = _exec(db_session, make_run, graph)
    calls = run.output_json["agent"]["tool_calls"]
    assert [c["status"] for c in calls] == ["ok", "ok"] and "duplicate" in calls[1]["summary"]
    assert len(_types(em, "tool_called")) == 1


def test_structured_fallback_validates_json_actions(db_session: Session, make_run):
    graph = _agent_graph(
        allowedTools=["calculator"], toolCallMode="structured",
        mockPlan=[
            {"text": "I think I should compute it"},  # invalid action -> corrective message
            {"text": '{"action": "tool", "tool": "calculator", "arguments": {"expression": "6 * 7"}}'},
            {"text": '{"action": "final", "answer": "42"}'},
        ],
    )
    run, em = _exec(db_session, make_run, graph)
    assert run.status == "completed", run.error_message
    assert run.output_json["text"] == "42" and run.output_json["agent"]["mode"] == "structured"
    decisions = [e.metadata_json["decision"] for e in _types(em, "agent_step")]
    assert decisions == ["invalid_action", "tool_calls", "final"]
    assert run.output_json["agent"]["tool_calls"][0]["status"] == "ok"


# --- durability: recovery resumes the loop; side effects happen once ------------------


def test_recovery_resumes_agent_loop_without_repeating_tool_calls(r, stream, settings, created, monkeypatch):
    """Crash after a side-effecting call completed but before its observation was
    checkpointed. Recovery re-executes that SAME logical call (same call_index):
    the receipt is reused, so one ticket; earlier model decisions are not redone."""
    from worker.engine import agent_loop
    from worker.engine.nodes import agent_node
    from worker.ai.providers.mock_provider import MockModelProvider

    graph = _agent_graph(
        allowedTools=["kb_search", "mock_create_ticket"],
        mockPlan=[
            {"tool": "kb_search", "args": {"query": "incident severity"}},
            {"tool": "mock_create_ticket", "args": {"title": "Checkout down", "severity": "critical"}},
            {"final": "Opened a SEV1 ticket."},
        ],
    )
    run_id = _make_run(created, graph)
    model_calls: list[int] = []

    class Counting(MockModelProvider):
        def generate(self, **kw):
            model_calls.append(1)
            return super().generate(**kw)

    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: Counting())
    real = agent_loop.run_tool_call
    state = {"crash": True}

    def crash_after_ticket(tool, tool_input, context, node_id, **kw):
        out = real(tool, tool_input, context, node_id, **kw)
        if tool.name == "mock_create_ticket" and state["crash"]:
            state["crash"] = False
            raise InjectedCrash("died after the ticket, before the observation was saved")
        return out

    monkeypatch.setattr(agent_loop, "run_tool_call", crash_after_ticket)
    w = _worker(r, stream, settings, "A")
    w.queue.publish(_job(run_id))
    with pytest.raises(InjectedCrash):
        w.tick(block_ms=200)
    assert len(model_calls) == 2  # kb decision + ticket decision (both saved)

    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert run.status == "completed", run.error_message
    assert len(model_calls) == 3  # only the final call after recovery
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(MockTicket).where(MockTicket.run_id == run_id)) == 1
    agent = run.output_json["agent"]
    assert agent["resumed"] is True
    assert [(c["index"], c["name"]) for c in agent["tool_calls"]] == [(0, "kb_search"), (1, "mock_create_ticket")]


def test_mock_delay_is_configurable_per_node(db_session: Session, make_run):
    """Phase 23: browser tests need one deliberately slow (abortable) step."""
    run, em = _exec(db_session, make_run, _agent_graph(executionMode="single", mockDelayMs=250))
    assert run.status == "completed", run.error_message
    (done,) = _types(em, "model_completed")
    assert done.latency_ms >= 250
