"""Operational views: queue depth, saturation, consumers, dead letters."""

from __future__ import annotations

from typing import Any

import redis
import json
import time

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models.workflow import Workflow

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

    def lane_stats(key: str) -> dict[str, Any]:
        info: dict[str, Any] = {"key": key, "length": redis_client.xlen(key)}
        try:
            groups = redis_client.xinfo_groups(key)
        except Exception:  # noqa: BLE001 - lane not created yet
            groups = []
        group = next((g for g in groups if _s(g.get("name")) == settings.run_consumer_group), None)
        if group is not None:
            info.update(pending=group.get("pending"), lag=group.get("lag"), consumers=group.get("consumers"))
        info["dead_letter_length"] = redis_client.xlen(f"{key}:dlq")
        return info

    stream: dict[str, Any] | None
    try:
        # Top-level fields describe the standard lane (unchanged shape); the
        # long lane (Phase 28) is reported under "lanes".
        stream = lane_stats(settings.run_stream_key)
        stream["lanes"] = {"standard": dict(stream), "long": lane_stats(f"{settings.run_stream_key}:long")}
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


WORKER_REGISTRY_PREFIX = "stagehand:workers:"


def workers(redis_client: redis.Redis) -> list[dict[str, Any]]:
    """Live workers (TTL registry keys written by each worker every ~5 s)."""
    out = []
    try:
        for key in redis_client.scan_iter(f"{WORKER_REGISTRY_PREFIX}*", count=100):
            raw = redis_client.get(key)
            if raw:
                info = json.loads(raw)
                info["seconds_since_seen"] = round(time.time() - float(info.get("last_seen", 0)), 1)
                out.append(info)
    except Exception:  # noqa: BLE001 - report what is available
        return out
    return sorted(out, key=lambda w: w.get("worker_id", ""))


# Analytics windows use now() (STABLE), not clock_timestamp() (VOLATILE): a
# volatile bound cannot drive an index range scan (measured in
# docs/performance.md). Lease/fencing SQL keeps clock_timestamp() for correctness.
_OVERVIEW_SQL = text(
    """
    WITH owned AS (
        SELECT r.* FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
        WHERE w.owner_id = :owner AND r.created_at > now() - make_interval(hours => :hours)
    )
    SELECT
      count(*)                                                    AS total,
      count(*) FILTER (WHERE status = 'completed')                AS completed,
      count(*) FILTER (WHERE status = 'failed')                   AS failed,
      count(*) FILTER (WHERE status = 'cancelled')                AS cancelled,
      count(*) FILTER (WHERE status = 'dead_lettered')            AS dead_lettered,
      count(*) FILTER (WHERE status = 'needs_reconciliation')     AS needs_reconciliation,
      count(*) FILTER (WHERE status IN ('queued', 'running'))     AS active,
      count(*) FILTER (WHERE attempt_count > 1)                   AS recovered,
      count(*) FILTER (WHERE termination_reason = 'budget_exceeded') AS budget_exceeded,
      percentile_cont(0.5) WITHIN GROUP (ORDER BY total_latency_ms)
          FILTER (WHERE status = 'completed')                     AS e2e_p50_ms,
      percentile_cont(0.95) WITHIN GROUP (ORDER BY total_latency_ms)
          FILTER (WHERE status = 'completed')                     AS e2e_p95_ms,
      percentile_cont(0.95) WITHIN GROUP (
          ORDER BY extract(epoch FROM started_at - created_at) * 1000)
          FILTER (WHERE started_at IS NOT NULL)                   AS queue_wait_p95_ms
    FROM owned
    """
)

_TREND_SQL = text(
    """
    SELECT date_trunc('hour', r.completed_at) AS hour,
           count(*) FILTER (WHERE r.status = 'completed') AS completed,
           count(*) FILTER (WHERE r.status <> 'completed') AS not_completed
    FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
    WHERE w.owner_id = :owner AND r.completed_at > now() - make_interval(hours => :hours)
    GROUP BY 1 ORDER BY 1
    """
)

_PROVIDER_SQL = text(
    """
    SELECT e.model_name, count(*) AS calls,
           avg(e.latency_ms) AS avg_ms,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY e.latency_ms) AS p95_ms,
           sum(e.input_tokens + e.output_tokens) AS tokens
    FROM trace_events_pg e JOIN workflows w ON w.id = e.workflow_id
    WHERE w.owner_id = :owner AND e.event_type = 'model_completed'
      AND e.timestamp > now() - make_interval(hours => :hours)
    GROUP BY e.model_name ORDER BY calls DESC
    """
)


def overview(db: Session, redis_client: redis.Redis, owner_id: Any, hours: int = 24,
             include_global: bool = False) -> dict[str, Any]:
    """The caller's run statistics, plus global queue/worker data for admins."""
    params = {"owner": owner_id, "hours": hours}
    row = db.execute(_OVERVIEW_SQL, params).mappings().one()
    runs = {k: (round(float(v), 1) if isinstance(v, float) else v) for k, v in row.items()}
    trend = [
        {"hour": r.hour.isoformat(), "completed": r.completed, "not_completed": r.not_completed}
        for r in db.execute(_TREND_SQL, params).all()
    ]
    providers, provider_source = _provider_stats(db, owner_id, hours)
    # Phase 18 moved routing state to the decision log; model_routing_stats is
    # no longer written, so the overview reads the same aggregates as /routing.
    from app.services.routing_service import list_stats

    routing = [
        {"route_key": r.route_key, "model": r.model_name, "policy": r.policy, "pulls": r.pulls,
         "pending": r.pending, "avg_reward": round(r.average_reward, 4),
         "avg_quality": round(r.average_quality_score, 4)}
        for r in list_stats(db, workflow_ids=select(Workflow.id).where(Workflow.owner_id == owner_id))[:100]
    ]
    return {
        "window_hours": hours,
        "queue": queue_status(db, redis_client) if include_global else None,
        "workers": workers(redis_client) if include_global else None,
        "runs": runs,
        "trend": trend,
        "providers": providers,
        "provider_source": provider_source,
        "routing": routing,
    }


_CH_PROVIDER_SQL = """
SELECT model_name, count() AS calls, avg(latency_ms) AS avg_ms,
       quantile(0.95)(latency_ms) AS p95_ms, sum(input_tokens + output_tokens) AS tokens
FROM trace_events
WHERE event_type = 'model_completed' AND workflow_id IN {wfs:Array(String)}
  AND timestamp > now() - toIntervalHour({hours:UInt32})
GROUP BY model_name ORDER BY calls DESC
"""


def _provider_stats(db: Session, owner_id: Any, hours: int) -> tuple[list[dict[str, Any]], str]:
    """Model latency/token stats from whichever trace store is configured."""
    settings = get_settings()
    if not settings.use_postgres_traces:
        try:
            from app.db.clickhouse import get_clickhouse

            wfs = [str(w) for w in db.scalars(select(Workflow.id).where(Workflow.owner_id == owner_id))]
            if not wfs:
                return [], "clickhouse"
            rows = get_clickhouse().query(_CH_PROVIDER_SQL, parameters={"wfs": wfs, "hours": hours}).result_rows
            return [
                {"model": m, "calls": int(c), "avg_ms": round(float(a or 0), 1),
                 "p95_ms": round(float(p or 0), 1), "tokens": int(t or 0)}
                for m, c, a, p, t in rows
            ], "clickhouse"
        except Exception:  # noqa: BLE001 - fall back to Postgres traces
            pass
    try:
        rows = db.execute(_PROVIDER_SQL, {"owner": owner_id, "hours": hours}).all()
        return [
            {"model": r.model_name, "calls": r.calls, "avg_ms": round(float(r.avg_ms or 0), 1),
             "p95_ms": round(float(r.p95_ms or 0), 1), "tokens": int(r.tokens or 0)}
            for r in rows
        ], "trace_events_pg"
    except Exception:  # noqa: BLE001
        db.rollback()
        return [], "unavailable"
