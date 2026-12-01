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

Re-publishing can create duplicate messages. That is safe: the run lease admits
one executor and duplicates of finished runs are acknowledged without work.

Only one sweeper runs at a time (Redis ``SET NX PX`` lock); rows are claimed
with ``FOR UPDATE SKIP LOCKED``.
"""

from __future__ import annotations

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

_MARK_SQL = text(
    "UPDATE workflow_runs SET dispatched_at = clock_timestamp() WHERE id = :id"
)


def sweep(
    session_factory: Callable[[], Session],
    queue: RunQueue,
    redis_client: redis.Redis,
    settings: Settings,
    owner: str,
    *,
    limit: int = 100,
) -> dict[str, int]:
    lock_ms = int(max(1.0, settings.sweep_interval_seconds) * 1000)
    if not redis_client.set(SWEEP_LOCK_KEY, owner, nx=True, px=lock_ms):
        return {"skipped": 1}

    counts = {"dispatched": 0, "orphans_redispatched": 0}
    db = session_factory()
    try:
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
            job: dict[str, Any] = {
                "run_id": str(row.id),
                "workflow_id": str(row.workflow_id),
                "workflow_version_id": str(row.workflow_version_id),
                "input": row.input_json or {},
                "run_config": row.run_config_json or {},
                "dispatched_by": "outbox_sweeper",
            }
            queue.publish(job)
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
        trim = safe_trim(queue, dlq_max_len=settings.dlq_max_len)
        counts.update(trim)
    except Exception:  # noqa: BLE001 - retention is housekeeping
        logger.warning("stream trim failed", exc_info=True)
    if any(counts.values()):
        logger.info("outbox sweep: %s", counts)
    return counts
