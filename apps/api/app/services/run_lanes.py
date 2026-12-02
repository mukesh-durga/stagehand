"""Run queue lanes: keep short runs from waiting behind long ones (Phase 28, A-SC-3).

Phase 24 measured head-of-line blocking in the single FIFO stream. Past the
mixed-workload knee, 70 ms runs waited behind 6 s runs (short-run p99 queue
wait 36 s at 50 runs/s offered).

A run is published to one of two lanes:

* ``standard``: ``RUN_STREAM_KEY``;
* ``long``: ``RUN_STREAM_KEY:long``. It is used for workflows whose recent
  completed runs took a median of at least ``LONG_RUN_THRESHOLD_SECONDS``.

The worker serves the standard lane first, borrows from the long lane when
the standard lane is empty, and lets a long run jump the backlog once it has
waited a bounded time, up to a per-worker long-slot cap (``worker/lanes.py``).
Neither lane can starve. The class is
learned from history, so a new workflow starts in the standard lane. Both
lanes are durable streams with the same consumer group, recovery and
dead-letter rules.

The classification is cached per workflow for ``_CACHE_SECONDS`` in this
process. It is computed after the run is committed, outside the admission
lock.
"""

from __future__ import annotations

import time
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings

STANDARD, LONG = "standard", "long"
_CACHE_SECONDS = 30.0
_HISTORY = 20
_cache: dict[uuid.UUID, tuple[float, str]] = {}

_MEDIAN_SQL = text(
    """
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (completed_at - started_at)))
      FROM (SELECT started_at, completed_at FROM workflow_runs
             WHERE workflow_id = :wf AND status = 'completed'
               AND started_at IS NOT NULL AND completed_at IS NOT NULL
             ORDER BY created_at DESC LIMIT :n) recent
    """
)


def stream_for(lane: str) -> str:
    key = get_settings().run_stream_key
    return f"{key}:long" if lane == LONG else key


def classify(db: Session, workflow_id: uuid.UUID) -> str:
    settings = get_settings()
    if not settings.run_lanes_enabled:
        return STANDARD
    now = time.monotonic()
    hit = _cache.get(workflow_id)
    if hit is not None and hit[0] > now:
        return hit[1]
    median = db.execute(_MEDIAN_SQL, {"wf": workflow_id, "n": _HISTORY}).scalar()
    lane = LONG if median is not None and float(median) >= settings.long_run_threshold_seconds else STANDARD
    if len(_cache) > 10_000:
        _cache.clear()
    _cache[workflow_id] = (now + _CACHE_SECONDS, lane)
    return lane
