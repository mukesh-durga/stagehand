"""Property-based / state-machine tests for runtime invariants (Phase 15).

Two Hypothesis state machines, each checked against a deliberately simple model:

* ``LedgerMachine`` -- the budget ledger under arbitrary interleavings of
  reserve / commit (under-, exact- and over-spend) / release / settle. Pure.
* ``OwnershipMachine`` -- leases, fencing and terminal immutability on REAL
  Postgres: arbitrary sequences of acquire, expire, fenced write, renew,
  handoff and finish by several workers.

Invariants are listed in docs/runtime-guarantees.md (I1-I10).
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from worker.engine.budget import BudgetLedger, BudgetLimits
from worker.engine.errors import BudgetExceededError

EPS = 1e-9

# --- budget ledger ---------------------------------------------------------------


class LedgerMachine(RuleBasedStateMachine):
    LIMIT_USD = 1.0
    LIMIT_TOKENS = 1000

    def __init__(self) -> None:
        super().__init__()
        self.ledger = BudgetLedger(BudgetLimits(max_cost_usd=self.LIMIT_USD, max_tokens=self.LIMIT_TOKENS))
        self.open: list = []
        self.consumed_usd = 0.0
        self.consumed_tokens = 0
        self.overrun_usd = 0.0
        self.last_consumed = 0.0

    @rule(cost=st.floats(0.0, 0.6), tokens=st.integers(0, 600))
    def reserve(self, cost: float, tokens: int) -> None:
        snap = self.ledger.snapshot()
        fits = (snap.consumed_usd + snap.reserved_usd + cost <= self.LIMIT_USD + EPS
                and snap.consumed_tokens + snap.reserved_tokens + tokens <= self.LIMIT_TOKENS)
        try:
            res = self.ledger.reserve(node_id="n", label="p", cost_usd=cost, tokens=tokens)
        except BudgetExceededError:
            assert not fits, "refused a reservation that fits"  # I2 (no false refusals)
            return
        assert fits, "admitted a reservation that does not fit"  # I1 (admission)
        self.open.append(res)

    @precondition(lambda self: self.open)
    @rule(i=st.integers(0, 10**6), ratio=st.sampled_from([0.0, 0.5, 1.0, 1.5]))
    def commit(self, i: int, ratio: float) -> None:
        res = self.open.pop(i % len(self.open))
        cost, tokens = res.cost_usd * ratio, int(res.tokens * ratio)
        self.ledger.commit(res, cost_usd=cost, tokens=tokens, cost_source="test")
        self.consumed_usd += cost
        self.consumed_tokens += tokens
        self.overrun_usd += max(0.0, cost - res.cost_usd)
        # A duplicate/late settlement is a no-op (idempotent).
        self.ledger.commit(res, cost_usd=cost, tokens=tokens, cost_source="test")

    @precondition(lambda self: self.open)
    @rule(i=st.integers(0, 10**6))
    def release(self, i: int) -> None:
        res = self.open.pop(i % len(self.open))
        self.ledger.release(res)
        self.ledger.release(res)

    @rule()
    def settle_outstanding(self) -> None:
        for res in self.open:
            self.consumed_usd += res.cost_usd
            self.consumed_tokens += res.tokens
        self.open.clear()
        self.ledger.settle_outstanding()

    @invariant()
    def accounting_matches_model(self) -> None:
        snap = self.ledger.snapshot()
        assert abs(snap.consumed_usd - self.consumed_usd) < 1e-6
        assert snap.consumed_tokens == self.consumed_tokens
        assert abs(snap.reserved_usd - sum(r.cost_usd for r in self.open)) < 1e-6
        assert snap.reserved_tokens == sum(r.tokens for r in self.open)

    @invariant()
    def spend_exceeds_limit_only_by_recorded_overrun(self) -> None:  # I3
        snap = self.ledger.snapshot()
        assert snap.consumed_usd + snap.reserved_usd <= self.LIMIT_USD + snap.overrun_usd + 1e-6

    @invariant()
    def consumed_is_monotone(self) -> None:  # I4
        now = self.ledger.snapshot().consumed_usd
        assert now >= self.last_consumed - 1e-12
        self.last_consumed = now


TestLedgerProperties = LedgerMachine.TestCase
TestLedgerProperties.settings = settings(max_examples=150, stateful_step_count=30, deadline=None)


# --- ownership on real Postgres ----------------------------------------------------

try:
    from sqlalchemy import delete, text

    from worker.db import SessionLocal
    from worker.engine.run_state import COMPLETED, FAILED
    from worker.engine.run_store import LeaseLostError, RunStore, renew_lease
    from worker.models import Workflow, WorkflowRun, WorkflowVersion

    with SessionLocal() as _db:
        _db.execute(text("SELECT 1"))
    _PG = True
except Exception:  # noqa: BLE001
    _PG = False

WORKERS = ("w1", "w2", "w3")


@pytest.mark.skipif(not _PG, reason="Postgres not available")
class OwnershipMachine(RuleBasedStateMachine):
    """Model: ``owner`` is the last successful acquirer; ``expired`` whether its
    lease has lapsed; ``terminal`` once any finish succeeded."""

    def __init__(self) -> None:
        super().__init__()
        self.db = SessionLocal()
        wf = Workflow(name="prop")
        self.db.add(wf)
        self.db.flush()
        v = WorkflowVersion(workflow_id=wf.id, version_number=1, graph_json={"nodes": [], "edges": []})
        self.db.add(v)
        self.db.flush()
        run = WorkflowRun(workflow_id=wf.id, workflow_version_id=v.id, status="queued", input_json={})
        self.db.add(run)
        self.db.commit()
        self.wf_id, self.run_id = wf.id, run.id
        self.store = RunStore(self.db)
        self.leases: dict[str, object] = {}
        self.owner: str | None = None
        self.expired = True  # queued: acquirable
        self.terminal = False
        self.last_token = 0

    def teardown(self) -> None:
        self.db.rollback()
        self.db.execute(delete(Workflow).where(Workflow.id == self.wf_id))
        self.db.commit()
        self.db.close()

    def _run(self):
        return self.store.get_run(self.run_id)

    @rule(w=st.sampled_from(WORKERS))
    def acquire(self, w: str) -> None:
        lease = self.store.acquire(self.run_id, w, 30)
        should = not self.terminal and self.expired
        assert (lease is not None) == should, (w, self.owner, self.expired, self.terminal)  # I5
        if lease is not None:
            assert lease.fencing_token > self.last_token  # I6: tokens strictly increase
            self.last_token = lease.fencing_token
            self.leases[w] = lease
            self.owner, self.expired = w, False

    @rule()
    def expire(self) -> None:
        self.db.execute(text("UPDATE workflow_runs SET lease_expires_at = clock_timestamp() - interval '1 second' "
                             "WHERE id = :id AND status = 'running'"), {"id": self.run_id})
        self.db.commit()
        self.expired = True

    @precondition(lambda self: self.leases)
    @rule(w=st.sampled_from(WORKERS))
    def fenced_write(self, w: str) -> None:
        lease = self.leases.get(w)
        if lease is None:
            return
        ok = True
        try:
            self.store.update_run(lease, self._run(), error_message=f"by {w}")
        except LeaseLostError:
            ok = False
        # I7: only the current owner of a non-terminal run can write. (An expired
        # but not yet superseded owner still holds the token: by design.)
        assert ok == (w == self.owner and not self.terminal), (w, self.owner, self.terminal)

    @precondition(lambda self: self.leases)
    @rule(w=st.sampled_from(WORKERS))
    def renew(self, w: str) -> None:
        lease = self.leases.get(w)
        if lease is None or lease.lost.is_set():
            return
        ok = renew_lease(SessionLocal, lease)
        # I8: renewal never revives an expired lease and never works for non-owners.
        assert ok == (w == self.owner and not self.expired and not self.terminal)

    @precondition(lambda self: self.leases)
    @rule(w=st.sampled_from(WORKERS))
    def handoff(self, w: str) -> None:
        lease = self.leases.get(w)
        if lease is None:
            return
        released = self.store.release_for_handoff(lease)
        assert released == (w == self.owner and not self.terminal)
        if released:
            self.expired = True

    @precondition(lambda self: self.leases)
    @rule(w=st.sampled_from(WORKERS), status=st.sampled_from([COMPLETED, FAILED]))
    def finish(self, w: str, status: str) -> None:
        lease = self.leases.get(w)
        if lease is None:
            return
        try:
            self.store.finish(lease, self._run(), status)
            ok = True
        except LeaseLostError:
            ok = False
        assert ok == (w == self.owner and not self.terminal)  # I9: terminal at most once
        if ok:
            self.terminal = True

    @invariant()
    def terminal_is_immutable(self) -> None:  # I10
        row = self.db.execute(text("SELECT status, lease_owner FROM workflow_runs WHERE id = :id"),
                              {"id": self.run_id}).first()
        self.db.commit()
        if self.terminal:
            assert row[0] in (COMPLETED, FAILED) and row[1] is None


TestOwnershipProperties = OwnershipMachine.TestCase
TestOwnershipProperties.settings = settings(
    max_examples=40, stateful_step_count=25, deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
