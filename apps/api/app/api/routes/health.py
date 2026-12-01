"""Health check endpoints."""

import logging

from fastapi import APIRouter
from sqlalchemy import text

from app.config import get_settings
from app.db.clickhouse import get_clickhouse
from app.db.postgres import engine
from app.db.redis import get_redis

router = APIRouter(tags=["health"])
logger = logging.getLogger(__name__)
# Audit A-SEC-5: these endpoints are public; driver errors carry host, port and
# DB user names. Details go to server logs only.


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness check. Always returns ok if the API process is up.

    Use this as the Render/Railway/Fly health check path — it never touches a
    backing service, so a transient DB/Redis blip won't recycle the instance.
    """
    return {"status": "ok"}


@router.get("/health/db")
def health_db() -> dict[str, str]:
    """Readiness check for PostgreSQL connectivity."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("health check failed: database: %s", exc)
        return {"status": "error", "database": "unavailable"}


@router.get("/health/redis")
def health_redis() -> dict[str, str]:
    """Readiness check for Redis connectivity (run queue + WS fanout)."""
    try:
        get_redis().ping()
        return {"status": "ok", "redis": "connected"}
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("health check failed: redis: %s", exc)
        return {"status": "error", "redis": "unavailable"}


@router.get("/health/clickhouse")
def health_clickhouse() -> dict[str, str]:
    """Readiness check for ClickHouse connectivity (trace analytics store).

    In hosted demo mode ClickHouse is disabled and traces are stored in Postgres;
    this returns ``disabled`` (not an error) so it never fails a deploy health check.
    """
    if not get_settings().clickhouse_enabled:
        return {
            "status": "disabled",
            "message": "ClickHouse disabled in hosted demo mode",
        }
    try:
        get_clickhouse().command("SELECT 1")
        return {"status": "ok", "clickhouse": "connected"}
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("health check failed: clickhouse: %s", exc)
        return {"status": "error", "clickhouse": "unavailable"}
