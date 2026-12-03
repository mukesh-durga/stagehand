"""Quota enforcement inside a run (Phase 45b).

``RunQuota`` is attached to a run's context and budget ledger by the
orchestrator. Every model call goes through ``metered_generate``, which asks
it to reserve before the call and settle after:

* Stagehand-hosted models (Ollama, the mock): one inference request, the
  worst-case tokens (prompt estimate plus max output) and, for image input,
  one vision request, against the user's and the platform's daily limits.
  Settled at the real token count; a failed call keeps its request (the
  attempt happened) and releases its tokens; an aborted call is charged in
  full (the provider may have done the work).
* A user's own key (BYOK): no Stagehand inference quota, but the estimated
  cost is reserved against the daily spend limit the user set for that
  credential, if any. Spend is stored in micro-USD.

Retries and fallbacks are separate calls and are each counted. A recovered
run re-executes only unfinished steps, and only their real calls are counted.
Reservations left open by a crash are charged in full when the run finishes
or by the periodic sweep. Document pages and audio seconds are charged when
they are actually processed (a cache hit costs nothing).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from worker import quota_ledger as ledger
from worker.config import get_settings
from worker.quota_ledger import QuotaExceededError

logger = logging.getLogger(__name__)

__all__ = ["QuotaExceededError", "RunQuota", "CallReservation"]


def _session():  # type: ignore[no-untyped-def]
    from worker import artifacts

    return artifacts.session_factory()


@dataclass
class CallReservation:
    ids: dict[str, str] = field(default_factory=dict)  # metric -> reservation id
    byok: bool = False


@dataclass
class RunQuota:
    owner_id: str | None
    run_id: str | None = None
    exempt_user: bool = False
    # False when QUOTA_ENABLED=false: hosted metrics (requests, tokens, pages,
    # audio) are not counted, but a personal credential's own daily spend limit
    # is still enforced. Before, quotas off returned no RunQuota at all, which
    # silently disabled the spend limit the UI promises (audit B-3).
    hosted: bool = True

    @classmethod
    def for_owner(cls, owner_id: Any, role: str | None, run_id: Any) -> RunQuota:
        s = get_settings()
        return cls(owner_id=str(owner_id) if owner_id else None, run_id=str(run_id) if run_id else None,
                   exempt_user=bool(s.quota_exempt_admins and role == "admin"), hosted=bool(s.quota_enabled))

    def scopes(self, metric: str) -> list[tuple[str, int | None]]:
        s = get_settings()
        out: list[tuple[str, int | None]] = []
        if self.owner_id and not self.exempt_user:
            out.append((f"user:{self.owner_id}", getattr(s, f"quota_user_{metric}")))
        out.append(("global", getattr(s, f"quota_global_{metric}")))
        return out

    def _reserve(self, metric: str, amount: int, scopes: list[tuple[str, int | None]] | None = None) -> str:
        rid = f"{metric}:{self.run_id or '-'}:{uuid.uuid4().hex}"
        with _session() as db:
            ledger.reserve(db, reservation_id=rid, metric=metric, amount=amount,
                           scopes=scopes if scopes is not None else self.scopes(metric), run_id=self.run_id)
        return rid

    def _settle(self, rid: str, actual: int | None) -> None:
        try:
            with _session() as db:
                ledger.settle(db, rid, actual)
        except Exception:  # noqa: BLE001 - left open, the sweep charges it in full later
            logger.warning("quota settlement deferred for %s", rid, exc_info=True)

    # --- model calls ------------------------------------------------------------

    def before_call(self, provider: Any, *, reserve_tokens: int, reserve_cost_usd: float,
                    vision: bool) -> CallReservation:
        kind = str(getattr(provider, "kind", ""))
        res = CallReservation(byok=kind.startswith("byok_"))
        try:
            if res.byok:
                info = getattr(provider, "info", None)
                limit = getattr(info, "daily_spend_limit_usd", None)
                scope = [(f"credential:{info.id}", None if limit is None else int(float(limit) * 1e6))]
                res.ids["byok_spend_microusd"] = self._reserve("byok_spend_microusd",
                                                               int(round(reserve_cost_usd * 1e6)), scope)
                return res
            if not self.hosted:
                return res
            res.ids["inference_requests"] = self._reserve("inference_requests", 1)
            res.ids["tokens"] = self._reserve("tokens", reserve_tokens)
            if vision:
                res.ids["vision_requests"] = self._reserve("vision_requests", 1)
        except QuotaExceededError:
            # Nothing was called: settle whatever was reserved before the
            # refusal at 0, including the request count (audit Q-10).
            for rid in res.ids.values():
                self._settle(rid, 0)
            raise
        return res

    def after_call(self, res: CallReservation, *, tokens: int, cost_usd: float) -> None:
        for metric, rid in res.ids.items():
            actual = {"tokens": tokens, "byok_spend_microusd": int(round(cost_usd * 1e6))}.get(metric)
            self._settle(rid, actual)

    def release(self, res: CallReservation) -> None:
        """No billable response: keep the request count, release tokens and spend."""
        for metric, rid in res.ids.items():
            self._settle(rid, None if metric in ("inference_requests", "vision_requests") else 0)

    def abort(self, res: CallReservation) -> None:
        """Interrupted mid-call: charge everything reserved."""
        for rid in res.ids.values():
            self._settle(rid, None)

    # --- processed media ---------------------------------------------------------

    @contextmanager
    def processing(self, metric: str, amount: int):  # type: ignore[no-untyped-def]
        """Reserve ``amount`` of ``metric`` around real work (pages, audio seconds)."""
        if not self.hosted:
            yield
            return
        rid = self._reserve(metric, amount)
        try:
            yield
        except BaseException as exc:
            # Work that ran and then timed out, crashed or was cancelled used
            # the hosted CPU: charge it (audit Q-2; before, a 300 s whisper
            # timeout cost 0 and could be repeated). Failures before any work
            # (program missing, bad input) cost nothing.
            self._settle(rid, None if _consumed(exc) else 0)
            raise
        self._settle(rid, None)

    def settle_run(self) -> int:
        if not self.run_id:
            return 0
        with _session() as db:
            return ledger.settle_stale(db, run_id=self.run_id)


def _consumed(exc: BaseException) -> bool:
    from worker.engine.errors import RunCancelledError
    from worker.media.proc import ProcessorError, ProcessorUnavailableError

    if isinstance(exc, ProcessorUnavailableError):
        return False
    return isinstance(exc, (ProcessorError, RunCancelledError))


def charged(quota: RunQuota | None, metric: str, amount: int, compute: Callable[[], Any]) -> Any:
    """Run ``compute`` under a quota reservation (no-op when quotas are off)."""
    if quota is None:
        return compute()
    with quota.processing(metric, amount):
        return compute()
