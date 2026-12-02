"""API Prometheus metrics.

Request metrics are labeled by the matched ROUTE TEMPLATE (e.g.
``/runs/{run_id}``), never the raw path, so ids cannot explode cardinality.
Business gauges (runs by state, queue depth, dead letters) are computed at
scrape time from Postgres and Redis.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily, REGISTRY
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)

REQUESTS = Counter(
    "stagehand_api_requests_total", "API requests", ["method", "route", "status_class"]
)
LATENCY = Histogram(
    "stagehand_api_request_duration_seconds", "API request latency", ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Any:
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            REQUESTS.labels(request.method, template, f"{status // 100}xx").inc()
            LATENCY.labels(request.method, template).observe(time.perf_counter() - start)


class StateCollector:
    """Scrape-time gauges from the databases (global, aggregate only)."""

    def collect(self):  # type: ignore[no-untyped-def]
        from sqlalchemy import func, select

        from app.config import get_settings
        from app.db.models.run import WorkflowRun
        from app.db.postgres import SessionLocal
        from app.db.redis import get_redis

        runs = GaugeMetricFamily("stagehand_runs", "Runs by status", labels=["status"])
        queue = GaugeMetricFamily("stagehand_queue", "Run queue stream state", labels=["kind"])
        try:
            with SessionLocal() as db:
                for status, n in db.execute(
                    select(WorkflowRun.status, func.count()).group_by(WorkflowRun.status)
                ).all():
                    runs.add_metric([status], n)
        except Exception:  # noqa: BLE001 - scrape must not fail
            logger.debug("runs gauge unavailable", exc_info=True)
        try:
            r = get_redis()
            key = get_settings().run_stream_key
            keys = [key, f"{key}:long"]  # both queue lanes (Phase 28)
            totals = {"length": 0, "dead_letters": 0, "pending": 0, "lag": 0}
            for k in keys:
                totals["length"] += r.xlen(k)
                totals["dead_letters"] += r.xlen(f"{k}:dlq")
                try:
                    groups = r.xinfo_groups(k)
                except Exception:  # noqa: BLE001 - lane not created yet
                    groups = []
                for g in groups:
                    totals["pending"] += g.get("pending") or 0
                    totals["lag"] += g.get("lag") or 0
            for name, value in totals.items():
                queue.add_metric([name], value)
        except Exception:  # noqa: BLE001
            logger.debug("queue gauge unavailable", exc_info=True)
        yield runs
        yield queue


_registered = False


def register_state_collector() -> None:
    global _registered
    if not _registered:
        REGISTRY.register(StateCollector())
        _registered = True


def metrics_response() -> Response:
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
