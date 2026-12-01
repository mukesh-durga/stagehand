"""Workflow run state machine.

    queued ──acquire──▶ running ──▶ completed | failed | cancelled
      │                  │  ▲
      │                  │  └── lease takeover (recovery): running → running,
      │                  │      fencing_token + 1, attempt_count + 1
      │                  ├──▶ needs_reconciliation ──resolve──▶ queued
      │                  └──▶ dead_lettered
      └──▶ cancelled | dead_lettered

Every transition is executed as a *conditional* UPDATE whose WHERE clause lists
the legal source states (see ``run_store``), so two workers racing on the same
run cannot both win. ``assert_transition`` validates transitions in code paths
that set status directly.
"""

from __future__ import annotations

QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
DEAD_LETTERED = "dead_lettered"
NEEDS_RECONCILIATION = "needs_reconciliation"

ALL_STATES = {
    QUEUED,
    RUNNING,
    COMPLETED,
    FAILED,
    CANCELLED,
    DEAD_LETTERED,
    NEEDS_RECONCILIATION,
}
TERMINAL_STATES = {COMPLETED, FAILED, CANCELLED, DEAD_LETTERED}

TRANSITIONS: dict[str, set[str]] = {
    QUEUED: {RUNNING, CANCELLED, DEAD_LETTERED},
    RUNNING: {RUNNING, COMPLETED, FAILED, CANCELLED, DEAD_LETTERED, NEEDS_RECONCILIATION},
    NEEDS_RECONCILIATION: {QUEUED, FAILED, CANCELLED},
    COMPLETED: set(),
    FAILED: set(),
    CANCELLED: set(),
    DEAD_LETTERED: set(),
}


class IllegalTransitionError(Exception):
    pass


def can_transition(src: str, dst: str) -> bool:
    return dst in TRANSITIONS.get(src, set())


def assert_transition(src: str, dst: str) -> None:
    if not can_transition(src, dst):
        raise IllegalTransitionError(f"illegal run transition {src!r} -> {dst!r}")


def sources_for(dst: str) -> list[str]:
    """States from which ``dst`` is reachable (used in conditional UPDATEs)."""
    return sorted(src for src, dsts in TRANSITIONS.items() if dst in dsts)
