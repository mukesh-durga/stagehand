"""Run budget ledger: concurrency-safe reservations against cost and token limits.

Protocol for every model call (including retries and fallbacks):

1. ``reserve``  — before the call, reserve the worst case: estimated input
   tokens + the configured ``max_tokens`` output, priced. Fails fast with
   ``BudgetExceededError`` if committed + outstanding + request > limit.
2. ``commit``   — after the call, replace the reservation with actual usage.
3. ``release``  — the call failed before the provider could bill (e.g. a
   connection error or budget refusal): return the reservation.
4. ``commit_reserved`` — outcome unknown (timeout, cancellation): charge the
   reserved worst case, since the provider may still bill.

Guarantee: no call *starts* unless its worst case fits in the remaining budget.
Spend can exceed the limit only if a provider reports more usage than the
reservation assumed (input-token under-estimate). Such overruns are recorded in
``overrun_usd`` / ``overrun_tokens`` and exhaust the budget for later calls.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from worker.engine.errors import BudgetExceededError

_EPS = 1e-12


@dataclass(frozen=True)
class BudgetLimits:
    max_cost_usd: float | None = None  # None = unlimited
    max_tokens: int | None = None  # None = unlimited


@dataclass
class Reservation:
    id: int
    node_id: str
    label: str
    cost_usd: float
    tokens: int
    state: str = "reserved"  # reserved | committed | released


@dataclass
class BudgetSnapshot:
    limit_usd: float | None
    limit_tokens: int | None
    consumed_usd: float
    consumed_tokens: int
    reserved_usd: float
    reserved_tokens: int
    overrun_usd: float
    overrun_tokens: int
    cost_sources: list[str] = field(default_factory=list)

    @property
    def remaining_usd(self) -> float | None:
        if self.limit_usd is None:
            return None
        return max(0.0, self.limit_usd - self.consumed_usd - self.reserved_usd)

    @property
    def remaining_tokens(self) -> int | None:
        if self.limit_tokens is None:
            return None
        return max(0, self.limit_tokens - self.consumed_tokens - self.reserved_tokens)

    def as_dict(self) -> dict[str, Any]:
        return {
            "limit_usd": self.limit_usd,
            "limit_tokens": self.limit_tokens,
            "consumed_usd": round(self.consumed_usd, 8),
            "consumed_tokens": self.consumed_tokens,
            "reserved_usd": round(self.reserved_usd, 8),
            "reserved_tokens": self.reserved_tokens,
            "remaining_usd": (
                round(self.remaining_usd, 8) if self.remaining_usd is not None else None
            ),
            "remaining_tokens": self.remaining_tokens,
            "overrun_usd": round(self.overrun_usd, 8),
            "overrun_tokens": self.overrun_tokens,
            "cost_sources": self.cost_sources,
        }


# on_warning(snapshot) is called once when utilization first crosses warn_ratio.
OnWarning = Callable[[BudgetSnapshot], None]


class BudgetLedger:
    def __init__(
        self,
        limits: BudgetLimits | None = None,
        *,
        consumed_usd: float = 0.0,
        consumed_tokens: int = 0,
        warn_ratio: float = 0.8,
        on_warning: OnWarning | None = None,
        on_change: OnWarning | None = None,
    ) -> None:
        self.limits = limits or BudgetLimits()
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._consumed_usd = float(consumed_usd)
        self._consumed_tokens = int(consumed_tokens)
        self._outstanding: dict[int, Reservation] = {}
        self._overrun_usd = 0.0
        self._overrun_tokens = 0
        self._cost_sources: set[str] = set()
        self._warn_ratio = warn_ratio
        self._warned = False
        self._on_warning = on_warning
        # Called (outside the lock) after every reserve/commit/release so the
        # orchestrator can persist reservations durably before a provider call.
        self._on_change = on_change

    # --- internals (call with lock held) ---

    def _reserved(self) -> tuple[float, int]:
        cost = sum(r.cost_usd for r in self._outstanding.values())
        tokens = sum(r.tokens for r in self._outstanding.values())
        return cost, tokens

    def _snapshot_locked(self) -> BudgetSnapshot:
        rc, rt = self._reserved()
        return BudgetSnapshot(
            limit_usd=self.limits.max_cost_usd,
            limit_tokens=self.limits.max_tokens,
            consumed_usd=self._consumed_usd,
            consumed_tokens=self._consumed_tokens,
            reserved_usd=rc,
            reserved_tokens=rt,
            overrun_usd=self._overrun_usd,
            overrun_tokens=self._overrun_tokens,
            cost_sources=sorted(self._cost_sources),
        )

    def _utilization_locked(self) -> float:
        ratios = []
        if self.limits.max_cost_usd:
            ratios.append(self._consumed_usd / self.limits.max_cost_usd)
        if self.limits.max_tokens:
            ratios.append(self._consumed_tokens / self.limits.max_tokens)
        return max(ratios, default=0.0)

    def _maybe_warn_locked(self) -> BudgetSnapshot | None:
        if self._warned or self._on_warning is None:
            return None
        if self._utilization_locked() >= self._warn_ratio:
            self._warned = True
            return self._snapshot_locked()
        return None

    # --- public API ---

    def ensure_available(self, node_id: str = "") -> None:
        """Raise if the budget is already exhausted (no headroom at all)."""
        with self._lock:
            rc, rt = self._reserved()
            lim = self.limits
            if lim.max_cost_usd is not None and (
                self._consumed_usd + rc >= lim.max_cost_usd - _EPS
            ):
                raise BudgetExceededError(
                    "cost", requested=0.0, available=0.0, limit=lim.max_cost_usd, node_id=node_id
                )
            if lim.max_tokens is not None and self._consumed_tokens + rt >= lim.max_tokens:
                raise BudgetExceededError(
                    "tokens", requested=0, available=0, limit=lim.max_tokens, node_id=node_id
                )

    def reserve(
        self, *, node_id: str, label: str, cost_usd: float, tokens: int
    ) -> Reservation:
        with self._lock:
            rc, rt = self._reserved()
            lim = self.limits
            if lim.max_cost_usd is not None:
                available = lim.max_cost_usd - self._consumed_usd - rc
                if cost_usd > available + _EPS:
                    raise BudgetExceededError(
                        "cost",
                        requested=cost_usd,
                        available=max(0.0, available),
                        limit=lim.max_cost_usd,
                        node_id=node_id,
                    )
            if lim.max_tokens is not None:
                available_t = lim.max_tokens - self._consumed_tokens - rt
                if tokens > available_t:
                    raise BudgetExceededError(
                        "tokens",
                        requested=tokens,
                        available=max(0, available_t),
                        limit=lim.max_tokens,
                        node_id=node_id,
                    )
            res = Reservation(next(self._ids), node_id, label, float(cost_usd), int(tokens))
            self._outstanding[res.id] = res
            snap = self._snapshot_locked()
        self._changed(snap, "reserve")
        return res

    def _changed(self, snap: BudgetSnapshot, kind: str) -> None:
        """kind: "reserve" (money may be committed by a provider call that is
        about to start) or "settle" (commit/release of an existing reservation)."""
        if self._on_change is not None:
            self._on_change(snap, kind)

    def commit(
        self, res: Reservation, *, cost_usd: float, tokens: int, cost_source: str
    ) -> None:
        warn = None
        with self._lock:
            if res.state != "reserved":
                return  # idempotent: late or duplicate settlement
            self._outstanding.pop(res.id, None)
            res.state = "committed"
            self._consumed_usd += float(cost_usd)
            self._consumed_tokens += int(tokens)
            self._cost_sources.add(cost_source)
            if cost_usd > res.cost_usd + _EPS:
                self._overrun_usd += cost_usd - res.cost_usd
            if tokens > res.tokens:
                self._overrun_tokens += tokens - res.tokens
            warn = self._maybe_warn_locked()
            snap = self._snapshot_locked()
        if warn is not None and self._on_warning is not None:
            self._on_warning(warn)
        self._changed(snap, "settle")

    def commit_reserved(self, res: Reservation, *, cost_source: str) -> None:
        """Charge the full reservation (outcome unknown: timeout/cancellation)."""
        self.commit(res, cost_usd=res.cost_usd, tokens=res.tokens, cost_source=cost_source)

    def release(self, res: Reservation) -> None:
        with self._lock:
            if res.state != "reserved":
                return
            self._outstanding.pop(res.id, None)
            res.state = "released"
            snap = self._snapshot_locked()
        self._changed(snap, "settle")

    def settle_outstanding(self) -> int:
        """At run end, conservatively charge any still-outstanding reservation."""
        with self._lock:
            pending = list(self._outstanding.values())
        for res in pending:
            self.commit_reserved(res, cost_source="estimated_conservative")
        return len(pending)

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            return self._snapshot_locked()

    @property
    def exhausted(self) -> bool:
        try:
            self.ensure_available()
        except BudgetExceededError:
            return True
        return False
