"""Durable daily quotas: atomic reservation, exactly-once settlement (Phase 45b).

Scopes are strings: ``user:<id>``, ``global``, ``credential:<id>``. A day is
a UTC calendar day: usage resets at 00:00 UTC.

``reserve`` admits ``amount`` against every (scope, limit) pair or none:

* the reservation row is inserted first, keyed by a caller-chosen id; if it
  already exists (a retried request, a recovered worker repeating the same
  step), nothing more is reserved;
* each scope is then updated with one conditional upsert
  (``used + reserved + amount <= limit``); if any scope refuses, the savepoint
  rolls everything back and ``QuotaExceededError`` names the scope, limit,
  current use and reset time.

``settle`` moves a reservation to ``used`` at its actual amount, once: the
state transition ``reserved -> settled`` is the guard. A worker that dies
mid-call leaves a reservation open; ``settle_stale`` charges it in full later
(conservative: the work may have happened).

Identical copies live in apps/api/app/core/quota_ledger.py and
apps/worker/worker/quota_ledger.py; a test keeps them identical.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

METRICS: dict[str, str] = {
    "runs": "Workflow runs",
    "inference_requests": "Model requests (Stagehand-hosted models)",
    "tokens": "Tokens (Stagehand-hosted models)",
    "vision_requests": "Vision requests (Stagehand-hosted models)",
    "audio_seconds": "Audio transcribed (seconds)",
    "document_pages": "Document pages processed",
    "upload_bytes": "Uploaded bytes",
    "byok_spend_microusd": "Estimated spend on your own provider key (micro-USD)",
}


class QuotaExceededError(Exception):
    def __init__(self, metric: str, scope: str, limit: int, used: int, reset_at: datetime) -> None:
        self.metric, self.scope, self.limit, self.used, self.reset_at = metric, scope, limit, used, reset_at
        who = "the platform's shared daily" if scope == "global" else "your daily" if scope.startswith("user:") \
            else "the daily spend limit you set for this credential:"
        super().__init__(f"Quota reached: {who} {METRICS.get(metric, metric).lower()} limit of {limit} "
                         f"(used {used}). It resets at {reset_at.isoformat()} (00:00 UTC).")

    @property
    def retry_after_s(self) -> int:
        return max(1, int((self.reset_at - datetime.now(timezone.utc)).total_seconds()))

    def as_dict(self) -> dict[str, Any]:
        return {"metric": self.metric, "scope": "global" if self.scope == "global" else self.scope.split(":")[0],
                "limit": self.limit, "used": self.used, "reset_at": self.reset_at.isoformat(),
                "retry_after_s": self.retry_after_s}


@dataclass(frozen=True)
class Reservation:
    id: str
    metric: str
    amount: int
    created: bool  # False: it already existed (idempotent repeat)


def today() -> date:
    return datetime.now(timezone.utc).date()


def reset_at(day: date | None = None) -> datetime:
    return datetime.combine((day or today()) + timedelta(days=1), time.min, tzinfo=timezone.utc)


_UPSERT = text("""
    INSERT INTO quota_usage (scope_key, day, metric, used, reserved, updated_at)
    VALUES (:scope, :day, :metric, 0, :amount, now())
    ON CONFLICT (scope_key, day, metric) DO UPDATE
       SET reserved = quota_usage.reserved + :amount, updated_at = now()
     WHERE quota_usage.used + quota_usage.reserved + :amount <= :limit
    RETURNING used, reserved
""")


def _current(db: Session, scope: str, day: date, metric: str) -> int:
    row = db.execute(text("SELECT used + reserved FROM quota_usage WHERE scope_key=:s AND day=:d AND metric=:m"),
                     {"s": scope, "d": day, "m": metric}).first()
    return int(row[0]) if row else 0


def reserve(db: Session, *, reservation_id: str, metric: str, amount: int,
            scopes: list[tuple[str, int | None]], run_id: Any = None) -> Reservation:
    """Reserve ``amount`` of ``metric`` in every scope (limit None = unlimited, still counted)."""
    amount = max(0, int(amount))
    day = today()
    with db.begin_nested():
        inserted = db.execute(text("""
            INSERT INTO quota_reservations (id, day, metric, scopes, amount, run_id, state)
            VALUES (:id, :day, :metric, CAST(:scopes AS jsonb), :amount, :run_id, 'reserved')
            ON CONFLICT (id) DO NOTHING RETURNING id
        """), {"id": reservation_id, "day": day, "metric": metric, "amount": amount,
               "scopes": json.dumps([s for s, _ in scopes]), "run_id": str(run_id) if run_id else None}).first()
        if inserted is None:
            return Reservation(reservation_id, metric, amount, created=False)
        for scope, limit in scopes:
            cap = (2**62) if limit is None else int(limit)
            if amount > cap:
                raise QuotaExceededError(metric, scope, cap, _current(db, scope, day, metric), reset_at(day))
            ok = db.execute(_UPSERT, {"scope": scope, "day": day, "metric": metric, "amount": amount,
                                      "limit": cap}).first()
            if ok is None:
                raise QuotaExceededError(metric, scope, cap, _current(db, scope, day, metric), reset_at(day))
    return Reservation(reservation_id, metric, amount, created=True)


def settle(db: Session, reservation_id: str, actual: int | None = None) -> bool:
    """Charge a reservation at ``actual`` (default: the reserved amount). Once only."""
    row = db.execute(text("""
        UPDATE quota_reservations
           SET state = 'settled', actual = COALESCE(:actual, amount), settled_at = now()
         WHERE id = :id AND state = 'reserved'
     RETURNING day, metric, scopes, amount, actual
    """), {"id": reservation_id, "actual": None if actual is None else max(0, int(actual))}).first()
    if row is None:
        return False
    day, metric, scopes, amount, charged = row
    for scope in (scopes if isinstance(scopes, list) else json.loads(scopes)):
        db.execute(text("""
            UPDATE quota_usage SET reserved = GREATEST(reserved - :amount, 0), used = used + :charged,
                   updated_at = now()
             WHERE scope_key = :scope AND day = :day AND metric = :metric
        """), {"amount": amount, "charged": charged, "scope": scope, "day": day, "metric": metric})
    return True


def charge(db: Session, *, reservation_id: str, metric: str, amount: int,
           scopes: list[tuple[str, int | None]], run_id: Any = None) -> Reservation:
    """Reserve and settle at once (counted events such as a run or an upload)."""
    res = reserve(db, reservation_id=reservation_id, metric=metric, amount=amount, scopes=scopes, run_id=run_id)
    if res.created:
        settle(db, reservation_id)
    return res


def settle_stale(db: Session, *, older_than: timedelta | None = None, run_id: Any = None) -> int:
    """Charge open reservations in full: those of a finished run, or older than
    ``older_than`` (a worker died mid-call). Returns how many were settled."""
    if run_id is not None:
        ids = [r[0] for r in db.execute(text(
            "SELECT id FROM quota_reservations WHERE state = 'reserved' AND run_id = :r"), {"r": str(run_id)})]
    else:
        cutoff = datetime.now(timezone.utc) - (older_than or timedelta(hours=1))
        ids = [r[0] for r in db.execute(text(
            "SELECT id FROM quota_reservations WHERE state = 'reserved' AND created_at < :c LIMIT 500"),
            {"c": cutoff})]
    return sum(1 for i in ids if settle(db, i))


def usage(db: Session, scope: str, day: date | None = None) -> dict[str, dict[str, int]]:
    rows = db.execute(text("SELECT metric, used, reserved FROM quota_usage WHERE scope_key=:s AND day=:d"),
                      {"s": scope, "d": day or today()})
    return {m: {"used": int(u), "reserved": int(r)} for m, u, r in rows}


def prune(db: Session, keep_days: int = 35) -> int:
    cutoff = today() - timedelta(days=keep_days)
    n = db.execute(text("DELETE FROM quota_usage WHERE day < :c"), {"c": cutoff}).rowcount or 0
    n += db.execute(text("DELETE FROM quota_reservations WHERE day < :c AND state = 'settled'"),
                    {"c": cutoff}).rowcount or 0
    return n
