"""Budget governance: ledger semantics, metered calls, and run-level enforcement."""

import threading
import time
from typing import Any

import pytest
from sqlalchemy.orm import Session

from worker.ai.pricing import estimate_input_tokens, price_for
from worker.ai.providers.base import ModelProviderError
from worker.ai.providers.mock_provider import MockModelProvider
from worker.engine import orchestrator
from worker.engine.budget import BudgetLedger, BudgetLimits
from worker.engine.context import ExecutionContext
from worker.engine.errors import BudgetExceededError
from worker.engine.metering import metered_generate
from worker.engine.nodes import agent_node
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.trace_emitter import TraceEmitter

MSGS = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"}]


def _worst_case(model: str = "mock-cheap", max_tokens: int = 512) -> float:
    est = estimate_input_tokens(MSGS)
    return price_for("mock", model).cost(est, max_tokens)


def _ctx(ledger: BudgetLedger) -> ExecutionContext:
    return ExecutionContext(
        run_id="r",
        workflow_id="w",
        workflow_version_id="v",
        input={"query": "hi"},
        run_config={},
        max_steps=25,
        max_runtime_seconds=120,
        max_cost_usd=ledger.limits.max_cost_usd or 0.0,
        emitter=TraceEmitter("r", "w", "v"),
        budget=ledger,
    )


def _use_provider(monkeypatch, factory) -> None:
    monkeypatch.setattr(agent_node, "get_provider", lambda settings=None: factory())


# --- ledger semantics -------------------------------------------------------


def test_reserve_rejected_before_call_when_exceeding_limit():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=0.001))
    with pytest.raises(BudgetExceededError) as ei:
        ledger.reserve(node_id="n", label="x", cost_usd=0.002, tokens=10)
    assert ei.value.kind == "cost"
    assert ledger.snapshot().reserved_usd == 0.0


def test_boundary_exact_fit_is_admitted_and_then_exhausted():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=0.01))
    res = ledger.reserve(node_id="n", label="x", cost_usd=0.01, tokens=1)
    ledger.commit(res, cost_usd=0.01, tokens=1, cost_source="simulated")
    assert ledger.exhausted
    with pytest.raises(BudgetExceededError):
        ledger.ensure_available("next")


def test_zero_budget_refuses_any_paid_call():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=0.0))
    with pytest.raises(BudgetExceededError):
        ledger.reserve(node_id="n", label="x", cost_usd=1e-9, tokens=1)


def test_reconciliation_replaces_reservation_with_actual():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    res = ledger.reserve(node_id="n", label="x", cost_usd=0.10, tokens=600)
    ledger.commit(res, cost_usd=0.02, tokens=50, cost_source="price_table")
    snap = ledger.snapshot()
    assert snap.consumed_usd == pytest.approx(0.02)
    assert snap.reserved_usd == 0.0
    assert snap.remaining_usd == pytest.approx(0.98)
    assert snap.overrun_usd == 0.0


def test_overrun_beyond_reservation_is_recorded():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    res = ledger.reserve(node_id="n", label="x", cost_usd=0.01, tokens=10)
    ledger.commit(res, cost_usd=0.03, tokens=30, cost_source="price_table")
    snap = ledger.snapshot()
    assert snap.overrun_usd == pytest.approx(0.02)
    assert snap.overrun_tokens == 20


def test_settlement_is_idempotent():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    res = ledger.reserve(node_id="n", label="x", cost_usd=0.1, tokens=10)
    ledger.commit(res, cost_usd=0.05, tokens=5, cost_source="simulated")
    ledger.commit(res, cost_usd=0.05, tokens=5, cost_source="simulated")
    ledger.release(res)
    assert ledger.snapshot().consumed_usd == pytest.approx(0.05)


def test_cancellation_cleanup_charges_outstanding_conservatively():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    ledger.reserve(node_id="a", label="x", cost_usd=0.2, tokens=100)
    released = ledger.reserve(node_id="b", label="x", cost_usd=0.3, tokens=100)
    ledger.release(released)
    assert ledger.settle_outstanding() == 1
    snap = ledger.snapshot()
    assert snap.consumed_usd == pytest.approx(0.2)
    assert snap.reserved_usd == 0.0
    assert "estimated_conservative" in snap.cost_sources


def test_token_limit_enforced_independently_of_cost():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=None, max_tokens=100))
    ledger.reserve(node_id="n", label="x", cost_usd=0.0, tokens=60)
    with pytest.raises(BudgetExceededError) as ei:
        ledger.reserve(node_id="n", label="x", cost_usd=0.0, tokens=50)
    assert ei.value.kind == "tokens"


def test_concurrent_reservations_never_exceed_limit():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=0.25))
    admitted: list[int] = []
    refused: list[int] = []
    barrier = threading.Barrier(50)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            res = ledger.reserve(node_id=f"n{i}", label="x", cost_usd=0.01, tokens=1)
        except BudgetExceededError:
            refused.append(i)
            return
        admitted.append(i)
        ledger.commit(res, cost_usd=0.01, tokens=1, cost_source="simulated")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(admitted) == 25
    assert len(refused) == 25
    assert ledger.snapshot().consumed_usd == pytest.approx(0.25)


def test_warning_fires_once_when_crossing_ratio():
    seen: list[Any] = []
    ledger = BudgetLedger(
        BudgetLimits(max_cost_usd=1.0), warn_ratio=0.5, on_warning=seen.append
    )
    for _ in range(4):
        r = ledger.reserve(node_id="n", label="x", cost_usd=0.2, tokens=1)
        ledger.commit(r, cost_usd=0.2, tokens=1, cost_source="simulated")
    assert len(seen) == 1
    assert seen[0].consumed_usd == pytest.approx(0.6)


# --- metered calls ----------------------------------------------------------


def test_metered_call_reconciles_to_provider_usage():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    out = metered_generate(
        ledger, MockModelProvider(), model="mock-cheap", messages=MSGS,
        temperature=0.0, max_tokens=512, node_id="n", label="primary",
    )
    snap = ledger.snapshot()
    assert out.usage_source == "provider_reported"
    assert out.reserved_cost_usd == pytest.approx(_worst_case())
    assert snap.consumed_usd == pytest.approx(out.response.estimated_cost_usd)
    assert snap.consumed_usd < out.reserved_cost_usd  # actual < worst case
    assert snap.reserved_usd == 0.0


def test_missing_usage_is_charged_at_worst_case():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    out = metered_generate(
        ledger, MockModelProvider(report_usage=False), model="mock-cheap",
        messages=MSGS, temperature=0.0, max_tokens=512, node_id="n", label="primary",
    )
    assert out.usage_source == "estimated_conservative"
    assert ledger.snapshot().consumed_usd == pytest.approx(_worst_case())
    assert out.response.cost_source == "estimated_conservative"


def test_provider_error_releases_reservation():
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    with pytest.raises(ModelProviderError):
        metered_generate(
            ledger, MockModelProvider(force_failure=True), model="mock-cheap",
            messages=MSGS, temperature=0.0, max_tokens=512, node_id="n", label="p",
        )
    snap = ledger.snapshot()
    assert snap.consumed_usd == 0.0 and snap.reserved_usd == 0.0


# --- agent node: retries, fallback, timeouts -----------------------------------


def test_retry_attempts_release_failed_reservations(monkeypatch):
    _use_provider(monkeypatch, lambda: MockModelProvider())
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    ctx = _ctx(ledger)
    node = {"id": "a", "type": "agent", "config": {"modelPolicy": "cheap", "failTimes": 2, "maxRetries": 2}}
    out = AgentNode().execute(node, ctx, {"q": "x"})
    completed = [e for e in ctx.emitter.events if e.event_type == "model_completed"]
    called = [e for e in ctx.emitter.events if e.event_type == "model_called"]
    assert len(called) == 3  # 2 failures + 1 success, each admitted by the ledger
    assert len(completed) == 1
    assert ledger.snapshot().consumed_usd == pytest.approx(completed[0].estimated_cost_usd)
    assert out["text"]


def test_fallback_call_is_metered(monkeypatch):
    _use_provider(monkeypatch, lambda: MockModelProvider())
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    ctx = _ctx(ledger)
    node = {
        "id": "a",
        "type": "agent",
        "config": {"modelPolicy": "cheap", "forceFailure": True, "maxRetries": 1, "fallbackModel": "strong"},
    }
    out = AgentNode().execute(node, ctx, {"q": "x"})
    completed = [e for e in ctx.emitter.events if e.event_type == "model_completed"]
    assert out["model"] == "mock-strong"
    assert completed[0].metadata_json["cost_source"] == "simulated"
    assert ledger.snapshot().consumed_usd == pytest.approx(completed[0].estimated_cost_usd)


def test_budget_refusal_is_not_retried_or_fallen_back(monkeypatch):
    _use_provider(monkeypatch, lambda: MockModelProvider())
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1e-7))
    ctx = _ctx(ledger)
    node = {"id": "a", "type": "agent", "config": {"maxRetries": 3, "fallbackModel": "strong"}}
    with pytest.raises(BudgetExceededError):
        AgentNode().execute(node, ctx, {"q": "x"})
    types = [e.event_type for e in ctx.emitter.events]
    assert "model_called" not in types  # refused before any provider call
    assert "fallback_used" not in types
    assert "retry_scheduled" not in types


class _IgnoresAbort(MockModelProvider):
    """A provider whose blocking call cannot be interrupted (no aborter)."""

    def generate(self, **kw):
        time.sleep(0.8)
        return super().generate(**kw)


def test_timed_out_call_keeps_reservation_until_settled(monkeypatch):
    """A call that ignores the abort is abandoned: its reservation stays
    outstanding until it settles or the run ends."""
    _use_provider(monkeypatch, lambda: _IgnoresAbort())
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    ctx = _ctx(ledger)
    node = {"id": "a", "type": "agent", "config": {"maxRetries": 0, "timeoutMs": 50, "maxTokens": 100}}
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        AgentNode().execute(node, ctx, {"q": "x"})
    # timeout (0.05 s) + abort grace (0.5 s): returned before the call ended (0.8 s)
    assert time.monotonic() - started < 0.75
    # The abandoned call may still be billed: it stays reserved.
    assert ledger.snapshot().reserved_usd > 0
    # Run-end cleanup charges it conservatively; a late completion is then ignored.
    ledger.settle_outstanding()
    charged = ledger.snapshot().consumed_usd
    time.sleep(0.45)
    assert ledger.snapshot().consumed_usd == pytest.approx(charged)
    assert ledger.snapshot().reserved_usd == 0.0


def test_timed_out_abortable_call_is_stopped_and_charged_in_full(monkeypatch):
    """Phase 17: a call that honours the abort stops at the timeout and its
    reservation is charged in full at once (the provider may have done work)."""
    _use_provider(monkeypatch, lambda: MockModelProvider(delay_ms=5000))
    ledger = BudgetLedger(BudgetLimits(max_cost_usd=1.0))
    ctx = _ctx(ledger)
    node = {"id": "a", "type": "agent", "config": {"maxRetries": 0, "timeoutMs": 50, "maxTokens": 100}}
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        AgentNode().execute(node, ctx, {"q": "x"})
    assert time.monotonic() - started < 0.35
    snap = ledger.snapshot()
    assert snap.reserved_usd == 0.0 and snap.consumed_usd > 0
    assert "aborted_conservative" in snap.cost_sources


# --- run-level enforcement -------------------------------------------------------


def _agents_graph(n: int, parallel: bool = False) -> dict[str, Any]:
    nodes = [{"id": "in", "type": "input", "config": {}}]
    edges = []
    prev = "in"
    for i in range(n):
        nid = f"a{i}"
        nodes.append({"id": nid, "type": "agent", "config": {"modelPolicy": "strong", "maxTokens": 400}})
        src = "in" if parallel else prev
        edges.append({"id": f"e{i}", "source": src, "target": nid})
        prev = nid
    nodes.append({"id": "out", "type": "output", "config": {}})
    if parallel:
        for i in range(n):
            edges.append({"id": f"o{i}", "source": f"a{i}", "target": "out"})
    else:
        edges.append({"id": "eo", "source": prev, "target": "out"})
    return {"nodes": nodes, "edges": edges}


def _one_call_worst_case() -> float:
    """Worst case of one strong call in _agents_graph (input is ~constant)."""
    msgs = [
        {"role": "system", "content": "You are a helpful agent."},
        {"role": "user", "content": '{"query": "go"}'},
    ]
    return price_for("mock", "mock-strong").cost(estimate_input_tokens(msgs), 400)


def _worst_case_provider(monkeypatch) -> None:
    # No usage reported -> every call is charged exactly its worst case, which
    # makes the number of admitted calls deterministic.
    _use_provider(monkeypatch, lambda: MockModelProvider(report_usage=False))


def test_run_terminates_when_budget_exhausted_mid_run(db_session: Session, make_run, monkeypatch):
    _worst_case_provider(monkeypatch)
    run = make_run(_agents_graph(3), input_json={"query": "go"})
    budget = _one_call_worst_case() * 1.5  # room for one call's worst case, not two
    result = orchestrator.execute_run(db_session, run, {"max_cost_usd": budget})

    assert result.status == "failed"
    assert result.termination_reason == "budget_exceeded"
    assert float(result.estimated_cost_usd) <= budget
    assert result.budget_json["limit_usd"] == pytest.approx(budget)
    assert result.run_config_json["max_cost_usd"] == pytest.approx(budget)


def test_budget_exceeded_trace_and_no_overspend(db_session: Session, make_run, monkeypatch):
    _worst_case_provider(monkeypatch)
    run = make_run(_agents_graph(4), input_json={"query": "go"})
    emitter = TraceEmitter.from_run(run)
    budget = _one_call_worst_case() * 2.5
    orchestrator.execute_run(db_session, run, {"max_cost_usd": budget}, emitter=emitter)

    types = [e.event_type for e in emitter.events]
    assert types.count("model_completed") == 2
    assert "budget_exceeded" in types
    exceeded = next(e for e in emitter.events if e.event_type == "budget_exceeded")
    assert exceeded.node_id == "a2"
    assert exceeded.metadata_json["kind"] == "cost"
    assert types[-1] == "run_failed"
    assert run.budget_json["consumed_usd"] <= budget
    assert run.total_input_tokens > 0 and run.total_output_tokens > 0


def test_independent_branches_share_one_budget(db_session: Session, make_run, monkeypatch):
    _worst_case_provider(monkeypatch)
    run = make_run(_agents_graph(3, parallel=True), input_json={"query": "go"})
    emitter = TraceEmitter.from_run(run)
    budget = _one_call_worst_case() * 1.5
    orchestrator.execute_run(db_session, run, {"max_cost_usd": budget}, emitter=emitter)
    assert [e.event_type for e in emitter.events].count("model_completed") == 1
    assert run.termination_reason == "budget_exceeded"
    assert run.budget_json["consumed_usd"] <= budget


def test_run_token_limit_terminates(db_session: Session, make_run, monkeypatch):
    _worst_case_provider(monkeypatch)
    run = make_run(_agents_graph(2), input_json={"query": "go"})
    orchestrator.execute_run(db_session, run, {"max_cost_usd": None, "max_tokens": 700})
    assert run.termination_reason == "budget_exceeded"
    assert run.budget_json["consumed_tokens"] <= 700


def test_successful_run_records_budget_and_reason(db_session: Session, make_run, monkeypatch):
    _use_provider(monkeypatch, lambda: MockModelProvider())
    run = make_run(_agents_graph(2), input_json={"query": "go"})
    orchestrator.execute_run(db_session, run, {"max_cost_usd": 1.0})
    assert run.status == "completed"
    assert run.termination_reason == "completed"
    assert run.budget_json["consumed_usd"] == pytest.approx(float(run.estimated_cost_usd))
    assert run.budget_json["reserved_usd"] == 0.0
    assert run.budget_json["cost_sources"] == ["simulated"]


def test_max_steps_still_enforced_with_reason(db_session: Session, make_run):
    run = make_run(_agents_graph(3), input_json={"query": "go"})
    orchestrator.execute_run(db_session, run, {"max_steps": 2})
    assert run.termination_reason == "max_steps_exceeded"
