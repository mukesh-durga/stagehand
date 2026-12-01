"""Execution context carried through a single workflow run."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections.abc import Callable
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

    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._started_monotonic
