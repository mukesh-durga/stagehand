"""Operational views: queue depth, saturation, consumers, dead letters."""

from __future__ import annotations

from typing import Any

import redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.run import WorkflowRun


def _s(v: Any) -> Any:
    return v.decode() if isinstance(v, bytes) else v


def queue_status(db: Session, redis_client: redis.Redis) -> dict[str, Any]:
    settings = get_settings()
    rows = db.execute(
        select(WorkflowRun.status, func.count())
        .where(WorkflowRun.status.in_(("queued", "running", "needs_reconciliation")))
        .group_by(WorkflowRun.status)
    ).all()
    by_status = {status: count for status, count in rows}
    active = by_status.get("queued", 0) + by_status.get("running", 0)

    stream: dict[str, Any] | None
    try:
        stream = {"key": settings.run_stream_key, "length": redis_client.xlen(settings.run_stream_key)}
        groups = redis_client.xinfo_groups(settings.run_stream_key)
        group = next((g for g in groups if _s(g.get("name")) == settings.run_consumer_group), None)
        if group is not None:
            stream.update(
                pending=group.get("pending"),
                lag=group.get("lag"),
                consumers=group.get("consumers"),
            )
        stream["dead_letter_length"] = redis_client.xlen(f"{settings.run_stream_key}:dlq")
    except Exception:  # noqa: BLE001 - report what is available
        stream = None

    return {
        "runs": {
            "queued": by_status.get("queued", 0),
            "running": by_status.get("running", 0),
            "needs_reconciliation": by_status.get("needs_reconciliation", 0),
        },
        "capacity": {
            "max_inflight_runs": settings.max_inflight_runs,
            "max_active_runs_per_workflow": settings.max_active_runs_per_workflow,
            "active": active,
            "saturation": round(active / settings.max_inflight_runs, 4)
            if settings.max_inflight_runs
            else None,
        },
        "stream": stream,
    }
