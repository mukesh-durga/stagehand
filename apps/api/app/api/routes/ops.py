"""Operational endpoints (queue saturation; expanded in the observability phase)."""

import hmac
from typing import Any

import redis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.config import get_settings
from app.core.metrics import metrics_response
from sqlalchemy.orm import Session

from app.api.authz import AdminUser, CurrentUser
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.services import auth_service, ops_service
from app.services.exceptions import InvalidTokenError

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/queue")
def queue_status(
    user: AdminUser,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> dict[str, Any]:
    return ops_service.queue_status(db, redis_client)


@router.get("/workers")
def list_workers(
    user: AdminUser, redis_client: redis.Redis = Depends(get_redis)
) -> list[dict[str, Any]]:
    return ops_service.workers(redis_client)


@router.get("/overview")
def overview(
    user: CurrentUser,
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> dict[str, Any]:
    # Queue and worker data are global (other tenants' load): admins only (A-SEC-6).
    return ops_service.overview(db, redis_client, user.id, hours, include_global=user.role == "admin")


metrics_router = APIRouter(tags=["ops"])


@metrics_router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request, db: Session = Depends(get_db)) -> Response:
    """Prometheus scrape endpoint.

    Allowed with ``Authorization: Bearer <METRICS_TOKEN>`` (scrapers) or an
    admin's access token. Without METRICS_TOKEN it is open in development
    (local Prometheus) and admin-only in production.
    """
    settings = get_settings()
    auth = request.headers.get("authorization", "")
    if settings.metrics_token and hmac.compare_digest(auth, f"Bearer {settings.metrics_token}"):
        return metrics_response()
    if auth.lower().startswith("bearer "):
        try:
            if auth_service.get_user_from_token(db, auth[7:].strip()).role == "admin":
                return metrics_response()
        except InvalidTokenError:
            pass
    if settings.metrics_token or settings.app_env == "production":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return metrics_response()
