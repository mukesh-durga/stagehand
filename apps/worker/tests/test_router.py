"""Conditional control flow: router branches, skip propagation, fan-in, recovery."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from worker.ai.providers.mock_provider import MockModelProvider
from worker.db import SessionLocal
from worker.engine import orchestrator
from worker.engine.nodes import agent_node
from worker.engine.trace_emitter import TraceEmitter
from worker.models import MockTicket, NodeExecution

from .durable_support import _crash, _job, _make_run, _nodes, _recover, _run, _worker


def _n(nid: str, typ: str, **config: Any) -> dict[str, Any]:
    return {"id": nid, "type": typ, "position": {"x": 0, "y": 0}, "config": config}


def _e(src: str, tgt: str, handle: str | None = None) -> dict[str, Any]:
    e = {"id": f"{src}->{tgt}:{handle}", "source": src, "target": tgt}
    if handle:
        e["sourceHandle"] = handle
    return e


def _triage(mode: str = "first_match", default: str | None = "other") -> dict[str, Any]:
    """in -> route -> {billing: b1 -> b2, technical: t1, other: o1} -> join -> out"""
    branches = [
        {"id": "billing", "condition": {"field": "category", "op": "eq", "value": "billing", "ci": True}},
        {"id": "technical", "condition": {"any": [
            {"field": "category", "op": "eq", "value": "technical"},
            {"field": "priority", "op": "gte", "value": 8},
        ]}},
    ]
    cfg: dict[str, Any] = {"branches": branches, "mode": mode}
    if default:
        branches.append({"id": "other", "condition": {"field": "category", "op": "eq", "value": "__never__"}})
        cfg["default"] = default
    nodes = [
        _n("in", "input"), _n("route", "router", **cfg),
        _n("b1", "tool", toolName="calculator", expression="1 + 1"),
        _n("b2", "tool", toolName="calculator", expression="2 + 2"),
        _n("t1", "tool", toolName="calculator", expression="3 + 3"),
        _n("o1", "tool", toolName="calculator", expression="4 + 4"),
        _n("join", "output"),
    ]
    edges = [
        _e("in", "route"),
        _e("route", "b1", "billing"), _e("b1", "b2"), _e("b2", "join"),
        _e("route", "t1", "technical"), _e("t1", "join"),
        _e("route", "o1", "other"), _e("o1", "join"),
    ]
    if not default:
        # Without the "other" branch its edge would name an undeclared branch,
        # which save-time and run-time validation both reject.
        nodes = [n for n in nodes if n["id"] != "o1"]
        edges = [e for e in edges if "o1" not in (e["source"], e["target"])]
    return {"nodes": nodes, "edges": edges}


def _exec(db: Session, make_run, graph, input_json):
    run = make_run(graph, input_json=input_json)
    em = TraceEmitter.from_run(run)
    orchestrator.execute_run(db, run, {"max_cost_usd": 1.0}, emitter=em)
    started = {e.node_id for e in em.events if e.event_type == "node_started"}
    skipped = {e.node_id for e in em.events if e.event_type == "node_skipped"}
    return run, em, started, skipped


def test_first_match_runs_only_selected_branch(db_session: Session, make_run):
    run, em, started, skipped = _exec(db_session, make_run, _triage(), {"category": "Billing "})
    assert run.status == "completed"
    assert {"b1", "b2"} <= started and not ({"t1", "o1"} & started)
    assert skipped == {"t1", "o1"}
    sel = next(e for e in em.events if e.event_type == "branch_selected")
    assert sel.metadata_json["selected"] == ["billing"]
    assert sel.metadata_json["evaluations"] == {"billing": True, "technical": False, "other": False}
    # Fan-in received only the active branch's output.
    assert run.output_json["result"]["result"] == 4.0
    rows = {r.node_id: r.status for r in db_session.scalars(
        select(NodeExecution).where(NodeExecution.run_id == run.id))}
    assert rows["t1"] == "skipped" and rows["o1"] == "skipped" and rows["b2"] == "completed"


def test_default_branch_when_nothing_matches(db_session: Session, make_run):
    run, em, started, skipped = _exec(db_session, make_run, _triage(), {"category": "sales"})
    sel = next(e for e in em.events if e.event_type == "branch_selected")
    assert sel.metadata_json["selected"] == ["other"] and sel.metadata_json["default_used"]
    assert "o1" in started and skipped == {"b1", "b2", "t1"}
    assert run.output_json["result"]["result"] == 8.0


def test_no_match_without_default_fails_the_run(db_session: Session, make_run):
    run, _, _, _ = _exec(db_session, make_run, _triage(default=None), {"category": "sales"})
    assert run.status == "failed"
    assert run.termination_reason == "node_failed"
    assert "no branch matched" in run.error_message


def test_all_matches_fans_out_and_fan_in_gets_only_active_inputs(db_session: Session, make_run):
    run, em, started, skipped = _exec(
        db_session, make_run, _triage(mode="all_matches"), {"category": "billing", "priority": 9}
    )
    assert run.status == "completed"
    assert {"b1", "b2", "t1"} <= started and skipped == {"o1"}
    # join has two active predecessors -> dict keyed by predecessor id
    assert set(run.output_json) == {"b2", "t1"}


def test_unselected_chain_is_skipped_transitively(db_session: Session, make_run):
    run, _, started, skipped = _exec(db_session, make_run, _triage(), {"category": "technical"})
    assert {"b1", "b2"} <= skipped  # b2 skipped because its only input (b1) was skipped
    assert "t1" in started


def test_legacy_router_without_branches_passes_through(db_session: Session, make_run):
    graph = {
        "nodes": [_n("in", "input"), _n("r", "router", condition=""),
                  _n("a", "tool", toolName="calculator", expression="1+1"),
                  _n("b", "tool", toolName="calculator", expression="2+2"), _n("out", "output")],
        "edges": [_e("in", "r"), _e("r", "a"), _e("r", "b"), _e("a", "out"), _e("b", "out")],
    }
    run, _, started, skipped = _exec(db_session, make_run, graph, {})
    assert run.status == "completed" and not skipped and {"a", "b"} <= started


def test_invalid_condition_fails_cleanly(db_session: Session, make_run):
    graph = _triage()
    graph["nodes"][1]["config"]["branches"][0]["condition"] = {"field": "x", "op": "regex", "value": ".*"}
    run, _, _, _ = _exec(db_session, make_run, graph, {"category": "billing"})
    assert run.status == "failed" and "unknown op" in run.error_message


def test_routing_is_deterministic_for_replay(db_session: Session, make_run):
    a = _exec(db_session, make_run, _triage(mode="all_matches"), {"category": "billing", "priority": 9})
    b = _exec(db_session, make_run, _triage(mode="all_matches"), {"category": "billing", "priority": 9})
    assert (a[2], a[3]) == (b[2], b[3])
    assert a[0].output_json == b[0].output_json


def test_branches_share_one_budget(db_session: Session, make_run, monkeypatch):
    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: MockModelProvider(report_usage=False))
    graph = _triage(mode="all_matches")
    for n in graph["nodes"]:
        if n["id"] in ("b1", "t1"):
            n.update(type="agent", config={"modelPolicy": "strong", "maxTokens": 400, "maxRetries": 0})
    run = make_run(graph, input_json={"category": "billing", "priority": 9})
    em = TraceEmitter.from_run(run)
    worst = 0.0045  # one strong 400-token call is ~$0.004 + input
    orchestrator.execute_run(db_session, run, {"max_cost_usd": worst * 1.2}, emitter=em)
    assert [e.event_type for e in em.events].count("model_completed") == 1
    assert run.termination_reason == "budget_exceeded"


# --- durability: routing decisions + side effects survive crashes -----------------------


def _ticket_route_graph() -> dict[str, Any]:
    graph = _triage()
    b1 = next(n for n in graph["nodes"] if n["id"] == "b1")
    b1["config"] = {"toolName": "mock_create_ticket", "title": "Billing: {{category}}", "severity": "high"}
    return graph


def test_recovery_reuses_routing_decision_and_receipts(r, stream, settings, created, calls):
    run_id = _make_run(created, _ticket_route_graph())
    with SessionLocal() as db:
        from sqlalchemy import text

        db.execute(text("UPDATE workflow_runs SET input_json = '{\"category\": \"billing\"}' WHERE id = :id"),
                   {"id": run_id})
        db.commit()
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    # Checkpoints: in(0), route(1), skips are not checkpoint hits, b1 ticket(2) -> crash after it.
    _crash(w1, "after_checkpoint", skip=2)
    nodes = _nodes(run_id)
    assert nodes["route"].status == "completed" and nodes["b1"].status == "completed"
    assert nodes["t1"].status == "skipped"

    _recover(r, stream, settings, run_id)
    run = _run(run_id)
    assert run.status == "completed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(MockTicket).where(MockTicket.run_id == run_id)) == 1
    final = _nodes(run_id)
    assert final["route"].attempt_count == 1  # decision reused, not re-evaluated
    assert final["t1"].status == "skipped" and final["o1"].status == "skipped"
