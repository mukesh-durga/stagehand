"""Run ownership (leases + fencing tokens) and durable step checkpoints.

Ownership model
---------------
A worker may execute a run only while it holds the run's lease:

* ``acquire`` is one conditional UPDATE: it succeeds only if the run is
  ``queued`` or ``running`` with an expired lease, and it increments both
  ``fencing_token`` and ``attempt_count``. Two workers racing on one run cannot
  both succeed.
* Every write a worker makes afterwards is *fenced*: inside one transaction it
  first locks the run row with ``SELECT ... FOR UPDATE`` filtered on
  ``(lease_owner, fencing_token, status='running')``. A worker whose lease was
  taken over sees no row and gets ``LeaseLostError``; its write is rolled back.
  Because the takeover UPDATE also needs that row lock, a stale worker can never
  commit after a newer owner acquired the run.
* Time comes from ``clock_timestamp()`` (wall clock), not ``now()`` (transaction
  start), so lease expiry is correct inside long transactions.

The store uses one session guarded by a re-entrant lock, so concurrent node
threads (Phase 4) serialize their (short) DB writes without sharing a session
unsafely.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from worker.engine.run_state import (
    COMPLETED,
    RUNNING,
    assert_transition,
)
from worker.models import NodeExecution, WorkflowRun


class LeaseLostError(Exception):
    """This worker no longer owns the run; it must stop without writing."""


@dataclass
class Lease:
    run_id: uuid.UUID
    worker_id: str
    fencing_token: int
    attempt: int
    ttl_seconds: float
    lost: threading.Event = field(default_factory=threading.Event)

    @property
    def is_recovery(self) -> bool:
        return self.attempt > 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_ACQUIRE_SQL = text(
    """
    UPDATE workflow_runs
       SET status = 'running',
           lease_owner = :worker_id,
           lease_expires_at = clock_timestamp() + make_interval(secs => :ttl),
           last_heartbeat_at = clock_timestamp(),
           fencing_token = fencing_token + 1,
           attempt_count = attempt_count + 1,
           started_at = coalesce(started_at, clock_timestamp()),
           updated_at = clock_timestamp()
     WHERE id = :run_id
       AND (status = 'queued'
            OR (status = 'running'
                AND (lease_expires_at IS NULL OR lease_expires_at < clock_timestamp())))
    RETURNING fencing_token, attempt_count
    """
)

_FENCE_SQL = text(
    """
    SELECT 1 FROM workflow_runs
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
       FOR UPDATE
    """
)

_RENEW_SQL = text(
    """
    UPDATE workflow_runs
       SET lease_expires_at = clock_timestamp() + make_interval(secs => :ttl),
           last_heartbeat_at = clock_timestamp()
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
    RETURNING 1
    """
)

_HANDOFF_SQL = text(
    """
    UPDATE workflow_runs
       SET lease_expires_at = clock_timestamp() - interval '1 second'
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
    RETURNING 1
    """
)


def _params(lease: Lease) -> dict[str, Any]:
    return {"run_id": lease.run_id, "worker_id": lease.worker_id, "token": lease.fencing_token}


def renew_lease(session_factory: Callable[[], Session], lease: Lease) -> bool:
    """Extend the lease from a *separate* session (heartbeat thread)."""
    db = session_factory()
    try:
        row = db.execute(_RENEW_SQL, {**_params(lease), "ttl": lease.ttl_seconds}).first()
        db.commit()
        return row is not None
    finally:
        db.close()


class RunStore:
    def __init__(self, db: Session, lock: threading.RLock | None = None) -> None:
        self.db = db
        self.lock = lock or threading.RLock()

    # --- ownership -------------------------------------------------------

    def acquire(self, run_id: uuid.UUID, worker_id: str, ttl_seconds: float) -> Lease | None:
        with self.lock:
            row = self.db.execute(
                _ACQUIRE_SQL, {"run_id": run_id, "worker_id": worker_id, "ttl": ttl_seconds}
            ).first()
            self.db.commit()
        if row is None:
            return None
        return Lease(run_id, worker_id, int(row[0]), int(row[1]), ttl_seconds)

    def _fence(self, lease: Lease) -> None:
        if lease.lost.is_set():
            raise LeaseLostError(f"lease on run {lease.run_id} lost")
        ok = self.db.execute(_FENCE_SQL, _params(lease)).first()
        if ok is None:
            self.db.rollback()
            lease.lost.set()
            raise LeaseLostError(
                f"run {lease.run_id}: fencing token {lease.fencing_token} is stale"
            )

    def release_for_handoff(self, lease: Lease) -> bool:
        """Graceful shutdown: expire our lease now so another worker can take over."""
        with self.lock:
            row = self.db.execute(_HANDOFF_SQL, _params(lease)).first()
            self.db.commit()
        return row is not None

    def cancel_requested(self, run_id: uuid.UUID) -> bool:
        with self.lock:
            return bool(
                self.db.execute(
                    text("SELECT cancel_requested_at IS NOT NULL FROM workflow_runs WHERE id = :id"),
                    {"id": run_id},
                ).scalar()
            )

    def get_run(self, run_id: uuid.UUID) -> WorkflowRun | None:
        with self.lock:
            run = self.db.get(WorkflowRun, run_id)
            if run is not None:
                self.db.refresh(run)
            return run

    # --- fenced run updates ---------------------------------------------

    def update_run(self, lease: Lease, run: WorkflowRun, **fields: Any) -> None:
        with self.lock:
            self._fence(lease)
            for key, value in fields.items():
                setattr(run, key, value)
            self.db.commit()

    def finish(self, lease: Lease, run: WorkflowRun, status: str, **fields: Any) -> None:
        """Fenced terminal transition; clears the lease."""
        assert_transition(RUNNING, status)
        with self.lock:
            self._fence(lease)
            run.status = status
            run.lease_owner = None
            run.lease_expires_at = None
            for key, value in fields.items():
                setattr(run, key, value)
            self.db.commit()

    def run_fenced(self, lease: Lease, fn: Callable[[Session], Any]) -> Any:
        """Run ``fn(session)`` in one transaction that holds the run's fence.

        Used for atomic side effects: the effect, its receipt and the ownership
        check commit (or roll back) together.
        """
        with self.lock:
            self._fence(lease)
            try:
                result = fn(self.db)
                self.db.commit()
                return result
            except BaseException:
                self.db.rollback()
                raise

    # --- checkpoints -----------------------------------------------------

    def load_checkpoints(self, run_id: uuid.UUID) -> dict[str, NodeExecution]:
        with self.lock:
            rows = self.db.scalars(
                select(NodeExecution).where(NodeExecution.run_id == run_id)
            ).all()
            return {r.node_id: r for r in rows}

    def node_started(
        self,
        lease: Lease,
        *,
        run: WorkflowRun,
        node_id: str,
        node_type: str,
        node_input: Any,
        depends_on: list[str],
    ) -> NodeExecution:
        with self.lock:
            self._fence(lease)
            row = self.db.scalar(
                select(NodeExecution).where(
                    NodeExecution.run_id == run.id, NodeExecution.node_id == node_id
                )
            )
            attempt_entry = {
                "worker_id": lease.worker_id,
                "fencing_token": lease.fencing_token,
                "run_attempt": lease.attempt,
                "started_at": _now_iso(),
                "status": RUNNING,
            }
            if row is None:
                row = NodeExecution(
                    run_id=run.id,
                    workflow_version_id=run.workflow_version_id,
                    node_id=node_id,
                    node_type=node_type,
                    invocation_id=f"{run.id}:{node_id}",
                    attempts_json=[],
                    depends_on=depends_on,
                    checkpoint_json={},
                )
                self.db.add(row)
            if row.status == RUNNING and row.attempts_json:
                # A previous owner crashed mid-step: close that attempt as interrupted.
                prev = [dict(a) for a in row.attempts_json]
                prev[-1]["status"] = "interrupted"
                prev[-1]["ended_at"] = _now_iso()
                row.attempts_json = prev
            row.status = RUNNING
            row.attempt_count = (row.attempt_count or 0) + 1
            row.attempts_json = [*(row.attempts_json or []), attempt_entry]
            row.input_json = node_input
            row.worker_id = lease.worker_id
            row.fencing_token = lease.fencing_token
            row.started_at = datetime.now(timezone.utc)
            row.error_message = None
            self.db.commit()
            return row

    def node_skipped(
        self,
        lease: Lease,
        *,
        run: WorkflowRun,
        node_id: str,
        node_type: str,
        depends_on: list[str],
    ) -> None:
        """Checkpoint a node that is not on any selected branch."""
        with self.lock:
            self._fence(lease)
            row = self.db.scalar(
                select(NodeExecution).where(
                    NodeExecution.run_id == run.id, NodeExecution.node_id == node_id
                )
            )
            if row is None:
                row = NodeExecution(
                    run_id=run.id,
                    workflow_version_id=run.workflow_version_id,
                    node_id=node_id,
                    node_type=node_type,
                    invocation_id=f"{run.id}:{node_id}",
                    attempts_json=[],
                    depends_on=depends_on,
                    checkpoint_json={},
                )
                self.db.add(row)
            row.status = "skipped"
            row.worker_id = lease.worker_id
            row.fencing_token = lease.fencing_token
            row.checkpoint_json = {**(row.checkpoint_json or {}), "skip_reason": "branch_not_selected"}
            self.db.commit()

    def node_finished(
        self,
        lease: Lease,
        row: NodeExecution,
        *,
        status: str,
        output: Any = None,
        error: str | None = None,
        latency_ms: int | None = None,
        usage: dict[str, Any] | None = None,
        checkpoint: dict[str, Any] | None = None,
        run: WorkflowRun | None = None,
        budget_json: dict[str, Any] | None = None,
    ) -> None:
        with self.lock:
            self._fence(lease)
            if run is not None and budget_json is not None:
                run.budget_json = budget_json  # same transaction as the checkpoint
            usage = usage or {}
            attempts = [dict(a) for a in (row.attempts_json or [])]
            if attempts:
                attempts[-1]["status"] = status
                attempts[-1]["ended_at"] = _now_iso()
                if error:
                    attempts[-1]["error"] = error[:500]
            row.attempts_json = attempts
            row.status = status
            row.output_json = output
            row.error_message = error
            row.latency_ms = latency_ms
            row.input_tokens = int(usage.get("input_tokens", 0))
            row.output_tokens = int(usage.get("output_tokens", 0))
            row.cost_usd = float(usage.get("cost_usd", 0.0))
            row.checkpoint_json = {**(row.checkpoint_json or {}), **(checkpoint or {})}
            row.completed_at = datetime.now(timezone.utc) if status == COMPLETED else None
            self.db.commit()
