"""Outbox sweeper: makes run dispatch recoverable.

The ``workflow_runs`` table is the outbox. The API commits a ``queued`` row with
``dispatched_at = NULL`` *before* publishing to Redis, then stamps
``dispatched_at`` after XADD succeeds. If the API dies (or Redis is down) in
between, the row is still queued and undispatched; this sweeper publishes it.

It also re-publishes:
* queued runs whose message may have been lost (dispatched long ago, never
  started, e.g. Redis restarted without persistence);
* orphaned running runs: lease expired and no live owner. Only runs acquired
  under the lease system (``attempt_count > 0``) qualify; pre-upgrade rows stuck
  in "running" are left for an operator (see docs/runbooks.md).

It also bridges ``main``'s legacy Redis list (``queue:workflow_runs``, audit
A-RC-4): jobs left there by a pre-upgrade API are popped and their runs, if
still queued, are published to the stream at once instead of waiting
``REDISPATCH_AFTER_SECONDS``. A crash between pop and publish loses only the
fast path: the run is still queued, and the re-dispatch rule above picks it up.

Re-publishing can create duplicate messages. That is safe: the run lease admits
one executor and duplicates of finished runs are acknowledged without work.

Only one sweeper runs at a time (Redis ``SET NX PX`` lock); rows are claimed
with ``FOR UPDATE SKIP LOCKED``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import redis
from sqlalchemy import text
from sqlalchemy.orm import Session

from worker.config import Settings
from worker.queue import RunQueue, safe_trim

logger = logging.getLogger(__name__)

SWEEP_LOCK_KEY = "lock:stagehand:outbox-sweeper"
LEGACY_RUN_QUEUE_KEY = "queue:workflow_runs"  # main's list; nothing writes it any more

_CANDIDATES_SQL = text(
    """
    SELECT id, workflow_id, workflow_version_id, input_json, run_config_json, status
      FROM workflow_runs
     WHERE (status = 'queued'
            AND ((dispatched_at IS NULL
                  AND created_at < clock_timestamp() - make_interval(secs => :grace))
                 OR dispatched_at < clock_timestamp() - make_interval(secs => :redispatch)))
        OR (status = 'running' AND attempt_count > 0
            AND (lease_expires_at IS NULL
                 OR lease_expires_at < clock_timestamp() - make_interval(secs => :orphan))
            AND (dispatched_at IS NULL
                 OR dispatched_at < clock_timestamp() - make_interval(secs => :orphan_redispatch)))
     ORDER BY created_at
     LIMIT :limit
       FOR UPDATE SKIP LOCKED
    """
)

_LEGACY_SQL = text(
    """
    SELECT id, workflow_id, workflow_version_id, input_json, run_config_json, status
      FROM workflow_runs
     WHERE id = ANY(CAST(:ids AS uuid[])) AND status = 'queued'
       FOR UPDATE SKIP LOCKED
    """
)

_MARK_SQL = text(
    "UPDATE workflow_runs SET dispatched_at = clock_timestamp() WHERE id = :id"
)


def _job(row: Any, dispatched_by: str, lane: str = "standard") -> dict[str, Any]:
    return {
        "lane": lane,
        "run_id": str(row.id),
        "workflow_id": str(row.workflow_id),
        "workflow_version_id": str(row.workflow_version_id),
        "input": row.input_json or {},
        "run_config": row.run_config_json or {},
        "dispatched_by": dispatched_by,
    }


def _lane(db: Session, row: Any, settings: Settings | None = None) -> str:
    """Re-publish into the run's queue lane (Phase 28)."""
    from worker.config import get_settings
    from worker.lanes import classify

    s = settings or get_settings()
    return classify(db, row.workflow_id, s.long_run_threshold_seconds, s.run_lanes_enabled)


def _legacy_run_ids(raw: list[str]) -> list[str]:
    ids = []
    for item in raw:
        try:
            run_id = json.loads(item)["run_id"]
            ids.append(str(run_id))
        except (ValueError, KeyError, TypeError):
            logger.warning("legacy queue: dropping an unreadable entry")
    return ids


def drain_legacy_list(db: Session, queue: RunQueue, redis_client: redis.Redis, key: str, limit: int) -> int:
    """Publish runs queued on the pre-upgrade list. Returns how many were published.

    Only the run id is taken from the entry; the job is rebuilt from the row,
    and only runs that are still ``queued`` are published.
    """
    raw = redis_client.lpop(key, limit)
    if not raw:
        return 0
    ids = _legacy_run_ids(list(raw) if isinstance(raw, list) else [raw])
    if not ids:
        return 0
    rows = db.execute(_LEGACY_SQL, {"ids": ids}).all()
    for row in rows:
        queue.publish(_job(row, "legacy_list_bridge", _lane(db, row)))
        db.execute(_MARK_SQL, {"id": row.id})
    return len(rows)


def sweep(
    session_factory: Callable[[], Session],
    queue: RunQueue,
    redis_client: redis.Redis,
    settings: Settings,
    owner: str,
    *,
    limit: int = 100,
    legacy_key: str | None = LEGACY_RUN_QUEUE_KEY,
) -> dict[str, int]:
    lock_ms = int(max(1.0, settings.sweep_interval_seconds) * 1000)
    if not redis_client.set(SWEEP_LOCK_KEY, owner, nx=True, px=lock_ms):
        return {"skipped": 1}

    counts = {"dispatched": 0, "orphans_redispatched": 0, "legacy_bridged": 0}
    db = session_factory()
    try:
        if legacy_key:
            counts["legacy_bridged"] = drain_legacy_list(db, queue, redis_client, legacy_key, limit)
        rows = db.execute(
            _CANDIDATES_SQL,
            {
                "grace": settings.dispatch_grace_seconds,
                "redispatch": settings.redispatch_after_seconds,
                "orphan": settings.orphan_grace_seconds,
                # Re-publish an orphan at most once per visibility window.
                "orphan_redispatch": settings.visibility_timeout_ms / 1000,
                "limit": limit,
            },
        ).all()
        for row in rows:
            queue.publish(_job(row, "outbox_sweeper", _lane(db, row, settings)))
            db.execute(_MARK_SQL, {"id": row.id})
            key = "orphans_redispatched" if row.status == "running" else "dispatched"
            counts[key] += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    # Bounded stream growth: drop acknowledged history (never pending entries).
    try:
        for lane in getattr(queue, "lanes", lambda: [queue])():
            for k, v in safe_trim(lane, dlq_max_len=settings.dlq_max_len).items():
                counts[k] = counts.get(k, 0) + v
    except Exception:  # noqa: BLE001 - retention is housekeeping
        logger.warning("stream trim failed", exc_info=True)
    if any(counts.values()):
        logger.info("outbox sweep: %s", counts)
    return counts
