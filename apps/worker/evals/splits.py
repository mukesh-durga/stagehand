"""Evaluation splits and the guard against held-out leakage (Phase 19).

  tuning       routing policies LEARN from these (replay, online warm-up)
  dev          choose parameters / compare variants (selection); may join
               tuning for the final fit once parameters are chosen
  heldout      final reporting only; never used to learn or select
  adversarial  robustness reporting (injection, unauthorized tools)

The routing dataset keeps its historical held-out set unchanged. Its former
``explore`` set is divided into tuning and dev (together: what policies learn
from), so earlier held-out numbers stay comparable. ``tasks_for(purpose)`` is how experiment code asks for data:
asking to learn from or select on held-out or adversarial tasks raises.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any, TypeVar

SPLITS = ("tuning", "dev", "heldout", "adversarial")
ADVERSARIAL_CATEGORIES = frozenset({"injection", "unauthorized_tool"})
ALLOWED = {
    "learn": {"tuning", "dev"},
    "select": {"dev"},
    "report": {"dev", "heldout"},
    "robustness": {"adversarial"},
}
T = TypeVar("T")


class SplitLeakError(RuntimeError):
    pass


def _bucket(task_id: str) -> int:
    return int(hashlib.sha256(task_id.encode()).hexdigest(), 16) % 100


def assign_split(task_id: str, category: str) -> str:
    """Suite tasks: adversarial by category, else 30/30/40 tuning/dev/heldout by stable hash."""
    if category in ADVERSARIAL_CATEGORIES:
        return "adversarial"
    b = _bucket(task_id)
    return "tuning" if b < 30 else "dev" if b < 60 else "heldout"


def tasks_for(purpose: str, tasks: Iterable[T], *, splits: Iterable[str] | None = None) -> list[T]:
    """Tasks a given purpose may use. ``splits`` narrows the allowed set;
    asking for a split outside it raises ``SplitLeakError``."""
    if purpose not in ALLOWED:
        raise ValueError(f"unknown purpose {purpose!r}")
    wanted = set(splits) if splits is not None else ALLOWED[purpose]
    leak = wanted - ALLOWED[purpose]
    if leak:
        raise SplitLeakError(f"{purpose!r} may not use {sorted(leak)} (allowed: {sorted(ALLOWED[purpose])})")
    return [t for t in tasks if getattr(t, "split", None) in wanted]


def counts(tasks: Iterable[Any]) -> dict[str, int]:
    out = {s: 0 for s in SPLITS}
    for t in tasks:
        out[t.split] = out.get(t.split, 0) + 1
    return out
