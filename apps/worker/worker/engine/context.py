"""Execution context carried through a single workflow run."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from worker.engine.budget import BudgetLedger


@dataclass
class ExecutionContext:
    run_id: str
    workflow_id: str
    workflow_version_id: str
    input: dict[str, Any]
    run_config: dict[str, Any]
    max_steps: int
    max_runtime_seconds: int
    max_cost_usd: float
    node_outputs: dict[str, Any] = field(default_factory=dict)
    step_count: int = 0
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    _started_monotonic: float = field(default_factory=time.monotonic)
    # TraceEmitter for nodes to emit model/tool events (set by the orchestrator).
    emitter: Any = None
    # DB session for nodes that need persistence (e.g. UCB routing reads).
    db: Any = None
    # Shared, lock-guarded budget ledger (cost + token limits) for the run.
    budget: BudgetLedger = field(default_factory=BudgetLedger)
    max_tokens: int | None = None
    # Set by the orchestrator when a node raises (termination_reason=node_failed).
    failed_node_id: str | None = None
    # Hook invoked after each node completes (live budget persistence).
    on_node_completed: Callable[[str], None] | None = None

    # --- durable execution (phase 2) ---
    # RunStore + Lease when the run is executed under a lease (None in unit tests).
    store: Any = None
    lease: Any = None
    run: Any = None
    # Completed checkpoints from earlier attempts: node_id -> NodeExecution.
    checkpoints: dict[str, Any] = field(default_factory=dict)
    reused_nodes: list[str] = field(default_factory=list)
    # Set on graceful shutdown; checked between steps.
    stop_event: threading.Event | None = None
    # Per-node model usage recorded by executors (thread-safe).
    node_usage: dict[str, dict[str, float]] = field(default_factory=dict)
    _usage_lock: threading.Lock = field(default_factory=threading.Lock)

    # --- parallel scheduling (phase 4) ---
    max_concurrency: int = 1
    # Set on sibling failure, user cancellation or deadline; nodes stop early.
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # Per-run retry budget shared by every node (prevents retry storms).
    retry_budget: Any = None
    # The workflow's owner (tenant). Artifacts are loaded only for this owner.
    owner_id: str | None = None
    # Daily quotas for this run (worker.quotas.RunQuota); None when disabled.
    quota: Any = None

    def db_call(self, fn: Callable[[Any], Any]) -> Any:
        """Run ``fn(session)`` safely from any node thread.

        With a RunStore the shared session is used under the store's lock, so
        concurrent branches never use the session at the same time.
        """
        if self.store is not None:
            return self.store.use(fn)
        return fn(self.db)

    def db_write(self, fn: Callable[[Any], Any]) -> Any:
        """Run a small write ``fn(session)`` and commit it.

        Under a lease the write is fenced (it commits only while this worker
        owns the run). Without a store it uses ``db`` directly; with neither
        it is a no-op that returns None."""
        if self.store is not None and self.lease is not None:
            return self.store.run_fenced(self.lease, fn)
        if self.store is not None:
            return self.store.use(lambda db: _commit_after(db, fn))
        if self.db is not None:
            return _commit_after(self.db, fn)
        return None

    def node_progress(self, node_id: str, key: str) -> Any:
        """Progress saved by an earlier attempt of this step (recovery), or None."""
        cp = (self.checkpoints or {}).get(node_id)
        if cp is None or getattr(cp, "status", None) == "completed":
            return None
        return (getattr(cp, "checkpoint_json", None) or {}).get(key)

    def save_node_progress(self, node_id: str, key: str, value: Any) -> None:
        """Durably record intra-step progress (no-op without a run lease)."""
        if self.store is not None and self.lease is not None and self.run is not None:
            self.store.save_node_progress(self.lease, self.run.id, node_id, key, value)

    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._started_monotonic

    def record_usage(
        self, node_id: str, *, input_tokens: int, output_tokens: int, cost_usd: float
    ) -> None:
        with self._usage_lock:
            u = self.node_usage.setdefault(
                node_id, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0}
            )
            u["input_tokens"] += input_tokens
            u["output_tokens"] += output_tokens
            u["cost_usd"] += cost_usd
            u["calls"] += 1


def _commit_after(db: Any, fn: Callable[[Any], Any]) -> Any:
    try:
        result = fn(db)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
