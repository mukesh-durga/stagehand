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

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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

logger = logging.getLogger(__name__)


def clean_for_db(value: Any) -> Any:
    """Make a value storable in Postgres text/JSONB.

    Postgres rejects NUL (U+0000) in text and JSONB. Model output can contain
    it, and a rejected checkpoint write is deterministic: before this, the
    same node re-executed on every redelivery (audit A-DX-1). NUL becomes
    U+FFFD; everything else is untouched.
    """
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd") if "\x00" in value else value
    if isinstance(value, dict):
        return {clean_for_db(k): clean_for_db(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_for_db(v) for v in value]
    return value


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
    # Set when node threads must stop at their next call boundary: the lease
    # was lost, the user requested cancellation (seen by the heartbeat), or the
    # run is failing fast. Used as the execution context's cancel_event.
    halt: threading.Event = field(default_factory=threading.Event)
    # Phase 21: every fenced transaction also reads the run's cancel flag.
    # ``cancel_seen`` latches it; ``fenced_since_check`` tells the scheduler a
    # fresh observation exists, so its step-boundary check needs no extra read.
    cancel_seen: threading.Event = field(default_factory=threading.Event)
    fenced_since_check: bool = False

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
    SELECT cancel_requested_at IS NOT NULL FROM workflow_runs
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
       FOR UPDATE
    """
)

# The fence and the budget write in ONE statement (Phase 21): the UPDATE takes
# the same row lock under the same predicates, and no row means a stale owner.
_FENCED_BUDGET_SQL = text(
    """
    UPDATE workflow_runs
       SET budget_json = CAST(:budget AS jsonb), updated_at = now()
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
    RETURNING cancel_requested_at IS NOT NULL
    """
)


class CancelRequestedError(Exception):
    """A step was about to start, but the run's cancellation is recorded."""

_RENEW_SQL = text(
    """
    UPDATE workflow_runs
       SET lease_expires_at = clock_timestamp() + make_interval(secs => :ttl),
           last_heartbeat_at = clock_timestamp()
     WHERE id = :run_id AND lease_owner = :worker_id
       AND fencing_token = :token AND status = 'running'
       -- never revive an expired lease (audit A-DX-5: a renewal racing a
       -- graceful handoff used to extend it again by a full TTL)
       AND lease_expires_at > clock_timestamp()
    RETURNING cancel_requested_at IS NOT NULL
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


_FINISHED_UNDER_SQL = text(
    """
    SELECT 1 FROM workflow_runs
     WHERE id = :run_id AND fencing_token = :token
       AND status NOT IN ('queued', 'running', 'dead_lettered')
    """
)


def finished_under_lease(session_factory: Callable[[], Session], lease: Lease) -> bool:
    """Whether a refused renewal only means the run already ended under this lease.

    ``finish()`` commits the terminal state (and clears the lease) before the
    orchestrator emits ``run_completed`` and stops the heartbeat. A tick in that
    window is refused; it must not mark the lease lost, or the emitter would
    suppress the run's terminal events (a race the Phase 26 clean-install
    check surfaced). A takeover always bumps the fencing token, and the only
    other writer that ends a running run is the dead-letter path (which needs
    an expired lease, so it is excluded): a terminal row that still carries
    our token was finished by this worker.
    """
    db = session_factory()
    try:
        return db.execute(_FINISHED_UNDER_SQL, {"run_id": lease.run_id, "token": lease.fencing_token}).first() is not None
    finally:
        db.close()


def renew_lease(session_factory: Callable[[], Session], lease: Lease) -> bool:
    """Extend the lease from a *separate* session (heartbeat thread).

    Returns False once the lease is gone. As a side channel it reports a
    pending user cancellation by setting ``lease.halt`` so running nodes stop
    at their next model/tool call instead of finishing the step (A-DX-4).
    """
    db = session_factory()
    try:
        row = db.execute(_RENEW_SQL, {**_params(lease), "ttl": lease.ttl_seconds}).first()
        db.commit()
        if row is not None and row[0]:
            lease.halt.set()
        return row is not None
    finally:
        db.close()


class RunStore:
    def __init__(self, db: Session, lock: threading.RLock | None = None) -> None:
        self.db = db
        self.lock = lock or threading.RLock()
        self._closed = False

    def close(self) -> None:
        """Refuse all further use (audit S-DX-1). Node threads abandoned at a
        deadline may still be running when the worker commits and closes the
        session; once closed, their DB calls fail with LeaseLostError instead
        of touching a session another thread is closing."""
        with self.lock:
            self._closed = True

    def use(self, fn: Callable[[Session], Any]) -> Any:
        """Run ``fn(session)`` under the store lock (unfenced reads, e.g. routing stats)."""
        with self._tx():
            return fn(self.db)

    @contextmanager
    def _tx(self) -> Iterator[None]:
        """Hold the store lock; on ANY error roll the session back.

        Audit A-DX-1: write paths other than ``run_fenced`` never rolled back.
        After a failed statement or commit the session stayed aborted, so the
        failure path's own write raised ``InternalError``/``InvalidRequestError``
        and the worker process died.
        """
        with self.lock:
            if self._closed:
                raise LeaseLostError("run store closed: the run's execution has ended")
            try:
                yield
            except BaseException:
                self._rollback()
                raise

    def _rollback(self) -> None:
        try:
            self.db.rollback()
        except Exception:  # noqa: BLE001 - a dead connection is discarded by the pool
            logger.warning("rollback failed; session will reconnect", exc_info=True)

    # --- ownership -------------------------------------------------------

    def acquire(self, run_id: uuid.UUID, worker_id: str, ttl_seconds: float) -> Lease | None:
        with self._tx():
            row = self.db.execute(
                _ACQUIRE_SQL, {"run_id": run_id, "worker_id": worker_id, "ttl": ttl_seconds}
            ).first()
            self.db.commit()
        if row is None:
            return None
        return Lease(run_id, worker_id, int(row[0]), int(row[1]), ttl_seconds)

    def _fence(self, lease: Lease) -> bool:
        """Lock the run row if we still own it; return whether cancellation is requested."""
        if lease.lost.is_set():
            raise LeaseLostError(f"lease on run {lease.run_id} lost")
        row = self.db.execute(_FENCE_SQL, _params(lease)).first()
        return self._observe_fence(lease, row)

    def _observe_fence(self, lease: Lease, row: Any) -> bool:
        if row is None:
            self.db.rollback()
            lease.lost.set()
            raise LeaseLostError(
                f"run {lease.run_id}: fencing token {lease.fencing_token} is stale"
            )
        cancelled = bool(row[0])
        if cancelled:
            lease.cancel_seen.set()
            lease.halt.set()  # as when the heartbeat reports it: in-flight calls stop
        lease.fenced_since_check = True
        return cancelled

    def release_for_handoff(self, lease: Lease) -> bool:
        """Graceful shutdown: expire our lease now so another worker can take over."""
        with self._tx():
            row = self.db.execute(_HANDOFF_SQL, _params(lease)).first()
            self.db.commit()
        return row is not None

    def cancel_requested(self, run_id: uuid.UUID) -> bool:
        with self._tx():
            return bool(
                self.db.execute(
                    text("SELECT cancel_requested_at IS NOT NULL FROM workflow_runs WHERE id = :id"),
                    {"id": run_id},
                ).scalar()
            )

    def get_run(self, run_id: uuid.UUID) -> WorkflowRun | None:
        with self._tx():
            # One SELECT that also overwrites any stale identity-map copy
            # (was ``get`` + ``refresh``: two SELECTs for a fresh session).
            return self.db.get(WorkflowRun, run_id, populate_existing=True)

    # --- fenced run updates ---------------------------------------------

    def update_run(self, lease: Lease, run: WorkflowRun, **fields: Any) -> None:
        with self._tx():
            self._fence(lease)
            for key, value in fields.items():
                setattr(run, key, clean_for_db(value))
            self.db.commit()

    def save_budget(self, lease: Lease, run: WorkflowRun, ledger: Any) -> None:
        """Persist the ledger's *current* state, read under the store lock.

        Audit A-DX-2: callers used to pass a snapshot taken before they got the
        lock, so a parallel branch's newer reservation could be overwritten by
        an older snapshot. Reading it here makes the stored value monotone.
        """
        with self._tx():
            self._fenced_budget_write(lease, run, ledger.snapshot().as_dict())
            self.db.commit()

    def _fenced_budget_write(self, lease: Lease, run: WorkflowRun, budget: dict[str, Any]) -> bool:
        """Fence + budget write as one UPDATE (caller holds the store lock and commits)."""
        import json as _json

        from sqlalchemy.orm.attributes import set_committed_value

        budget = clean_for_db(budget)
        row = self.db.execute(
            _FENCED_BUDGET_SQL, {**_params(lease), "budget": _json.dumps(budget, default=str)}
        ).first()
        cancelled = self._observe_fence(lease, row)
        # Keep the in-memory row in step without marking it dirty.
        set_committed_value(run, "budget_json", budget)
        return cancelled

    def finish(
        self,
        lease: Lease,
        run: WorkflowRun,
        status: str,
        *,
        in_same_tx: Callable[[Session], None] | None = None,
        **fields: Any,
    ) -> None:
        """Fenced terminal transition; clears the lease.

        ``in_same_tx`` adds rows that must commit atomically with the terminal
        state (usage events, audit A-TR-3). It runs in a SAVEPOINT: if it fails,
        the terminal transition still commits without those rows.
        """
        assert_transition(RUNNING, status)
        with self._tx():
            self._fence(lease)
            run.status = status
            run.lease_owner = None
            run.lease_expires_at = None
            for key, value in fields.items():
                setattr(run, key, clean_for_db(value))
            if in_same_tx is not None:
                try:
                    with self.db.begin_nested():
                        in_same_tx(self.db)
                except Exception:  # noqa: BLE001 - never block the terminal write
                    logger.warning("run %s: same-transaction extras failed", run.id, exc_info=True)
            self.db.commit()

    def run_fenced(self, lease: Lease, fn: Callable[[Session], Any]) -> Any:
        """Run ``fn(session)`` in one transaction that holds the run's fence.

        Used for atomic side effects: the effect, its receipt and the ownership
        check commit (or roll back) together.
        """
        with self._tx():
            self._fence(lease)
            result = fn(self.db)
            self.db.commit()
            return result

    # --- checkpoints -----------------------------------------------------

    def save_node_progress(self, lease: Lease, run_id: uuid.UUID, node_id: str,
                           key: str, value: Any) -> None:
        """Fenced, atomic update of one key in a step's ``checkpoint_json``.

        Used for intra-step progress (a dynamic agent's decisions and completed
        tool calls) so recovery resumes the step instead of replaying it.
        """
        import json as _json

        with self._tx():
            self._fence(lease)
            self.db.execute(
                text(
                    "UPDATE node_executions SET checkpoint_json = "
                    "coalesce(checkpoint_json, '{}'::jsonb) || jsonb_build_object(:k, CAST(:v AS jsonb)) "
                    "WHERE run_id = :r AND node_id = :n"
                ),
                {"k": key, "v": _json.dumps(clean_for_db(value), default=str), "r": run_id, "n": node_id},
            )
            self.db.commit()

    def load_checkpoints(self, run_id: uuid.UUID) -> dict[str, NodeExecution]:
        with self._tx():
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
        with self._tx():
            if self._fence(lease):
                # Checked under the run's row lock, atomically with the start:
                # no step starts once cancellation is recorded.
                self.db.rollback()
                raise CancelRequestedError(f"run {run.id}: cancellation requested")
            # First acquisition: no attempt has written step rows yet, so the
            # lookup is skipped (Phase 21). The unique (run_id, node_id)
            # constraint turns a wrong assumption into an error, not a duplicate.
            row = None if lease.attempt == 1 else self.db.scalar(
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
            row.input_json = clean_for_db(node_input)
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
        with self._tx():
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
        ledger: Any = None,
    ) -> None:
        with self._tx():
            if run is not None and ledger is not None:
                # Fence and budget in one statement (Phase 21); the snapshot is
                # read under the lock (audit A-DX-2): never older than a
                # reservation another branch already persisted.
                self._fenced_budget_write(lease, run, ledger.snapshot().as_dict())
            else:
                self._fence(lease)
            if ledger is None and run is not None and budget_json is not None:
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
            row.output_json = clean_for_db(output)
            error = clean_for_db(error)
            row.error_message = error
            row.latency_ms = latency_ms
            row.input_tokens = int(usage.get("input_tokens", 0))
            row.output_tokens = int(usage.get("output_tokens", 0))
            row.cost_usd = float(usage.get("cost_usd", 0.0))
            row.checkpoint_json = {**(row.checkpoint_json or {}), **(checkpoint or {})}
            row.completed_at = datetime.now(timezone.utc) if status == COMPLETED else None
            self.db.commit()
