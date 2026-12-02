"""Phase 25: connector tools through the real engine (Redis + Postgres + worker)
against the local mock enterprise systems.

Covers customer-specific adaptation (same workflow, different connections), the
retry/receipt behaviour of each safety class, the A-TL-7 in-flight lookup race,
and the agent allowlist as an authentication boundary.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select, text

from worker.db import SessionLocal
from worker.engine.trace import run_events_key
from worker.models import ToolReceipt
from worker.tools import receipts

from .durable_support import _job, _make_run, _run, _worker
from .integration_support import MockSystems


def _tool(nid: str, tool: str, **cfg: Any) -> dict[str, Any]:
    return {"id": nid, "type": "tool", "config": {"toolName": tool, **cfg}}


def _chain(*nodes: dict[str, Any]) -> dict[str, Any]:
    allnodes = [{"id": "in", "type": "input", "config": {}}, *nodes, {"id": "out", "type": "output", "config": {}}]
    ids = [n["id"] for n in allnodes]
    return {"nodes": allnodes, "edges": [{"id": f"{a}-{b}", "source": a, "target": b} for a, b in zip(ids, ids[1:])]}


def _execute(r, stream, settings, created, graph: dict[str, Any], run_input: dict[str, Any]) -> uuid.UUID:
    run_id = _make_run(created, graph)
    with SessionLocal() as db:
        db.execute(text("UPDATE workflow_runs SET input_json = CAST(:i AS jsonb) WHERE id = :id"),
                   {"i": json.dumps(run_input), "id": run_id})
        db.commit()
    w = _worker(r, stream, settings, f"w-{uuid.uuid4().hex[:6]}")
    w.queue.publish(_job(run_id))
    for _ in range(20):
        w.tick(block_ms=200)
        if _run(run_id).status not in ("queued", "running"):
            break
    return run_id


def _receipt(run_id: uuid.UUID, node_id: str) -> ToolReceipt:
    with SessionLocal() as db:
        return db.scalar(select(ToolReceipt).where(ToolReceipt.run_id == run_id, ToolReceipt.node_id == node_id))


class _Event:
    def __init__(self, raw: str) -> None:
        d = json.loads(raw)
        self.event_type, self.tool_name = d["event_type"], d.get("tool_name")
        self.error_message = d.get("error_message") or (d.get("metadata_json") or {}).get("reason")


_REDIS: list[Any] = []


def _events(run_id: uuid.UUID, *types: str) -> list[_Event]:
    """From the run's live list (the trace store backend differs between setups)."""
    import redis as _redis

    from worker.config import get_settings

    if not _REDIS:
        _REDIS.append(_redis.Redis.from_url(get_settings().redis_url, decode_responses=True))
    events = [_Event(x) for x in _REDIS[0].lrange(run_events_key(str(run_id)), 0, -1)]
    return [e for e in events if e.event_type in types]


HANDBOOK = ("Refunds: annual plans are refundable within 30 days of purchase. Monthly plans are not refundable. "
            "Escalate chargebacks to the billing team within one business day.")
RUNBOOK = ("Database failover: promote the replica, then rotate the connection string. Page the on-call DBA "
           "if replication lag exceeds 30 seconds.")


def _support_flow(customer: str) -> dict[str, Any]:
    """The same workflow shape for every customer; only the connections differ."""
    return _chain(
        _tool("search", f"{customer}_kb__search", query="{{question}}", top_k=2),
        _tool("ticket", f"{customer}_desk__create_ticket", title="Customer question needs follow-up",
              severity="high", description="{{result.context}}"),
    )


def test_same_workflow_adapts_to_each_customers_systems(r, stream, settings, created, connected: MockSystems):
    for customer, doc in (("acme", HANDBOOK), ("globex", RUNBOOK)):
        ingest = _chain(_tool("ingest", f"{customer}_docs__ingest_document", title="{{title}}", text="{{text}}"))
        run_id = _execute(r, stream, settings, created, ingest, {"title": f"{customer} handbook", "text": doc})
        assert _run(run_id).status == "completed", _run(run_id).error_message

    acme = _execute(r, stream, settings, created, _support_flow("acme"), {"question": "are annual plans refundable"})
    globex = _execute(r, stream, settings, created, _support_flow("globex"), {"question": "replication lag failover"})
    for run_id in (acme, globex):
        assert _run(run_id).status == "completed", _run(run_id).error_message

    state = connected.snapshot()
    tickets = {t["tenant"]: t for t in state["tickets"]}
    # Each customer's own scheme, queue and tags; each customer's own knowledge.
    assert (tickets["acme"]["priority"], tickets["acme"]["queue"], tickets["acme"]["tags"]) == ("P2", "ACME-SUP", ["acme"])
    assert (tickets["globex"]["priority"], tickets["globex"]["queue"], tickets["globex"]["tags"]) == ("high", "OPS",
                                                                                                    ["globex"])
    assert "annual plans are refundable" in tickets["acme"]["body"]
    assert "promote the replica" in tickets["globex"]["body"] and "refund" not in tickets["globex"]["body"]
    assert {d["collection"] for d in state["documents"] if d["tenant"] == "acme"} == {"acme-handbook"}


def test_lost_response_on_a_keyed_effect_is_retried_without_duplicating(r, stream, settings, created,
                                                                        connected: MockSystems):
    connected.faults("acme", "create_ticket", "lost_response")
    flow = _chain(_tool("ticket", "acme_desk__create_ticket", title="Printer on fire", severity="critical"))
    run_id = _execute(r, stream, settings, created, flow, {})
    assert _run(run_id).status == "completed", _run(run_id).error_message
    state = connected.snapshot()
    assert len(state["tickets"]) == 1  # applied once, replayed once
    assert [e["outcome"] for e in state["log"]] == ["applied", "replayed"]
    assert _receipt(run_id, "ticket").state == "succeeded"
    assert _run(run_id).output_json["result"]["replayed"] is True
    assert len(_events(run_id, "retry_scheduled")) == 1


def test_lost_response_on_a_lookup_effect_is_found_not_repeated(r, stream, settings, created, connected: MockSystems):
    connected.faults("acme", "ingest_document", "lost_response")
    flow = _chain(_tool("ingest", "acme_docs__ingest_document", title="t", text="hello world"))
    run_id = _execute(r, stream, settings, created, flow, {})
    assert _run(run_id).status == "completed", _run(run_id).error_message
    assert len(connected.snapshot()["documents"]) == 1
    rec = _receipt(run_id, "ingest")
    assert rec.state == "succeeded"
    assert [a["status"] for a in rec.attempts_json] == ["started", "unknown", "succeeded"]
    assert all(a.get("deadline_ms") for a in rec.attempts_json if a["status"] == "started")


def _in_flight_flow() -> dict[str, Any]:
    # The engine gives up on the call after 300 ms (node timeout; the abandoned
    # thread is given 0.5 s more), while the target is still working on it and
    # applies it at ~1.5 s, before the request's 2 s deadline: the attempt is
    # still in flight when the retry runs.
    return _chain(_tool("ingest", "acme_docs__ingest_document", title="t", text="in flight", timeoutMs=300))


def test_lookup_waits_for_an_in_flight_attempt_a_tl_7(r, stream, settings, created, connected: MockSystems):
    connected.faults("acme", "ingest_document", "slow_apply:1500")
    run_id = _execute(r, stream, settings, created, _in_flight_flow(), {})
    assert _run(run_id).status == "completed", _run(run_id).error_message
    assert len(connected.snapshot()["documents"]) == 1  # the in-flight attempt's effect was found, not repeated
    waits = [e for e in _events(run_id, "retry_scheduled") if "may still reach the target" in (e.error_message or "")]
    assert waits, "the retry waited for the previous attempt's deadline"


def test_without_the_deadline_wait_the_lookup_race_duplicates(r, stream, settings, created, connected: MockSystems,
                                                              monkeypatch):
    """Negative control: the race A-TL-7 describes is real on this path."""
    monkeypatch.setattr(receipts, "_in_flight_until", lambda row, tool: 0)
    connected.faults("acme", "ingest_document", "slow_apply:1500")
    _execute(r, stream, settings, created, _in_flight_flow(), {})
    import time

    time.sleep(1.5)  # let the abandoned attempt land
    assert len(connected.snapshot()["documents"]) == 2


def test_auth_failure_is_permanent_and_not_retried(r, stream, settings, created, connected: MockSystems):
    connected.tokens["acme"]["helpdesk"] = "rotated"  # the server's view changes; the worker's token is now wrong
    connected.state.tenants["acme"].tokens["helpdesk"] = "rotated"
    flow = _chain(_tool("ticket", "acme_desk__create_ticket", title="x"))
    run_id = _execute(r, stream, settings, created, flow, {})
    run = _run(run_id)
    assert run.status == "failed" and "HTTP 403" in (run.error_message or "")
    assert _events(run_id, "retry_scheduled") == []
    assert _receipt(run_id, "ticket").state == "failed"  # definitely not applied
    assert connected.snapshot()["tickets"] == []


def test_agent_allowlist_bounds_which_customer_system_a_model_can_reach(r, stream, settings, created,
                                                                       connected: MockSystems):
    """A model asking for another customer's connection is refused before any call."""
    agent = {"id": "ag", "type": "agent", "config": {
        "modelPolicy": "cheap", "prompt": "answer", "executionMode": "tools", "maxRetries": 0,
        "allowedTools": ["acme_kb__search"],
        "mockPlan": [{"tool": "globex_kb__search", "args": {"query": "failover"}},
                     {"tool": "acme_kb__search", "args": {"query": "refund"}},
                     {"final": "done"}]}}
    run_id = _execute(r, stream, settings, created, _chain(agent), {"question": "q"})
    assert _run(run_id).status == "completed", _run(run_id).error_message
    rejected = _events(run_id, "tool_request_rejected")
    assert [e.tool_name for e in rejected] == ["globex_kb__search"]
    called = [e.tool_name for e in _events(run_id, "tool_called")]
    assert called == ["acme_kb__search"]
    searched = [e for e in connected.snapshot()["log"] if e["tenant"] == "globex"]
    assert searched == []


def test_a_connection_restricted_to_one_account_is_refused_for_others(r, stream, settings, created, tmp_path,
                                                                     mock_systems: MockSystems):
    """allowed_owners is enforced by the worker before any request is sent."""
    from worker.integrations.loader import load_connections
    from worker.tools.registry import unregister_tool

    owner = uuid.uuid4()
    with SessionLocal() as db:
        db.execute(text("INSERT INTO users (id, name, email, password_hash) VALUES (:i, 'o', :e, 'x')"),
                   {"i": owner, "e": f"owner-{owner.hex[:8]}@example.com"})
        db.commit()
    data = mock_systems.connections(acme_kb={"allowed_owners": [str(owner)]})
    path = tmp_path / "integrations.json"
    path.write_text(json.dumps(data))
    names = load_connections(str(path), env=mock_systems.env())
    try:
        flow = _chain(_tool("search", "acme_kb__search", query="refund"))
        denied = _execute(r, stream, settings, created, flow, {})  # workflow without that owner
        run = _run(denied)
        assert run.status == "failed" and "not available to the workflow's owner" in (run.error_message or "")
        assert mock_systems.snapshot()["log"] == []  # nothing reached the target

        allowed = _make_run(created, flow)
        with SessionLocal() as db:
            db.execute(text("UPDATE workflows SET owner_id = :o WHERE id = (SELECT workflow_id FROM workflow_runs "
                            "WHERE id = :r)"), {"o": owner, "r": allowed})
            db.commit()
        w = _worker(r, stream, settings, "w-allowed")
        w.queue.publish(_job(allowed))
        for _ in range(20):
            w.tick(block_ms=200)
            if _run(allowed).status not in ("queued", "running"):
                break
        assert _run(allowed).status == "completed", _run(allowed).error_message
    finally:
        for name in names:
            unregister_tool(name)
        with SessionLocal() as db:
            db.execute(text("UPDATE workflows SET owner_id = NULL WHERE owner_id = :o"), {"o": owner})
            db.execute(text("DELETE FROM users WHERE id = :o"), {"o": owner})
            db.commit()
