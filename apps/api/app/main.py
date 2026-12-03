"""FastAPI application entrypoint."""

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import (
    artifacts,
    auth,
    health,
    ops,
    providers,
    routing,
    runs,
    templates,
    tools,
    usage,
    webhooks,
    workflows,
    ws,
)
from app.config import get_settings
from app.core import production_guard, safe_logging
from app.core.metrics import MetricsMiddleware, register_state_collector
from app.core.quota_ledger import QuotaExceededError
from app.core.hardening import (
    BodySizeLimitMiddleware,
    ConcurrencyLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
    unhandled_exception_handler,
)
from app.db.postgres import SessionLocal
from app.services.template_service import seed_templates

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Production refuses development-only or unsafe settings before serving.
    production_guard.enforce(get_settings())
    # Idempotently seed gallery templates on startup.
    try:
        with SessionLocal() as db:
            count = seed_templates(db)
            db.commit()
        if count:
            logger.info("seeded %d templates", count)
    except Exception:  # noqa: BLE001 - never block startup on seeding
        logger.warning("template seeding skipped", exc_info=True)
    # Artifact retention, abandoned uploads and quota-ledger pruning: now and
    # then periodically (audit Q-4; also POST /artifacts/maintenance/purge).
    run_maintenance()
    stop = threading.Event()
    interval = get_settings().retention_interval_seconds
    loop = None
    if interval > 0:
        loop = threading.Thread(target=_maintenance_loop, args=(stop, interval), name="retention", daemon=True)
        loop.start()
    try:
        yield
    finally:
        stop.set()


def run_maintenance(max_passes: int = 20) -> dict[str, int]:
    """Purge expired artifacts (500 per pass, until none are left) and prune
    old quota-ledger rows. Never raises."""
    totals = {"purged": 0, "kept_in_use": 0, "stale_rows": 0, "stale_parts": 0, "ledger_pruned": 0}
    try:
        from app.core import quota_ledger
        from app.services.artifact_service import purge_expired

        for _ in range(max_passes):
            with SessionLocal() as db:
                result = purge_expired(db)
            for k, v in result.items():
                totals[k] = totals.get(k, 0) + v
            if result.get("purged", 0) < 500:
                break
        with SessionLocal() as db:
            totals["ledger_pruned"] = quota_ledger.prune(db)
            from sqlalchemy import text

            # Sessions expired a week ago can never authenticate again; their
            # refresh tokens go with them (ON DELETE CASCADE). Phase 61.
            totals["sessions_purged"] = db.execute(text(
                "DELETE FROM auth_sessions WHERE expires_at < now() - interval '7 days'")).rowcount or 0
            days = get_settings().trace_retention_days
            if days > 0:  # Postgres trace history (free-tier fallback store)
                totals["traces_pruned"] = db.execute(text(
                    "DELETE FROM trace_events_pg WHERE timestamp < now() - make_interval(days => :d)"),
                    {"d": days}).rowcount or 0
            db.commit()
        if any(totals.values()):
            logger.info("maintenance: %s", totals)
    except Exception:  # noqa: BLE001 - never break the API on maintenance
        logger.warning("maintenance pass skipped", exc_info=True)
    return totals


def _maintenance_loop(stop: threading.Event, interval: float) -> None:
    while not stop.wait(interval):
        run_maintenance()


def quota_exceeded_handler(request: Any, exc: Exception) -> JSONResponse:
    """A daily quota is exhausted: 429 with when it resets and what else to do."""
    from app.services.quota_service import OPTIONS

    assert isinstance(exc, QuotaExceededError)
    return JSONResponse(status_code=429, headers={"Retry-After": str(exc.retry_after_s)},
                        content={"detail": str(exc), "quota": exc.as_dict(), "options": OPTIONS})


def create_app() -> FastAPI:
    settings = get_settings()
    safe_logging.install()

    app = FastAPI(
        title="Stagehand API",
        version="0.1.0",
        description="Trace-first multi-agent workflow platform — backend API.",
        lifespan=lifespan,
        # The interactive docs and schema map every endpoint; not served in production.
        docs_url=None if settings.app_env == "production" else "/docs",
        redoc_url=None if settings.app_env == "production" else "/redoc",
        openapi_url=None if settings.app_env == "production" else "/openapi.json",
    )

    # Innermost, so its 503s still get CORS, request-id and security headers.
    app.add_middleware(ConcurrencyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        # X-CSRF-Token: the cookie-authenticated /auth/refresh and /auth/logout.
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-CSRF-Token"],
        expose_headers=["X-Request-ID", "Retry-After", "X-Trace-Total", "X-Trace-Truncated"],
    )
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestIdMiddleware)
    # Uploads get their own, larger cap (plus multipart framing); every other
    # route keeps MAX_REQUEST_BYTES.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes,
                       overrides={("POST", "/artifacts"): settings.max_upload_bytes + 65_536})
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.secure_cookies)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.add_exception_handler(QuotaExceededError, quota_exceeded_handler)

    app.include_router(health.router)
    app.include_router(ops.router)
    app.include_router(ops.metrics_router)
    register_state_collector()
    app.include_router(auth.router)
    app.include_router(workflows.router)
    app.include_router(runs.router)
    app.include_router(tools.router)
    app.include_router(routing.router)
    app.include_router(templates.router)
    app.include_router(usage.router)
    app.include_router(ws.router)
    app.include_router(webhooks.router)
    app.include_router(artifacts.router)
    app.include_router(providers.router)

    return app


app = create_app()
