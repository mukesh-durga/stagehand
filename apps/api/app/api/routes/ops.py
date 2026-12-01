"""Operational endpoints (queue saturation; expanded in the observability phase)."""

from typing import Any

import redis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.config import get_settings
from app.core.metrics import metrics_response
from sqlalchemy.orm import Session

from app.api.authz import CurrentUser
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.services import ops_service

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/queue")
def queue_status(
    user: CurrentUser,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> dict[str, Any]:
    return ops_service.queue_status(db, redis_client)


@router.get("/workers")
def list_workers(
    user: CurrentUser, redis_client: redis.Redis = Depends(get_redis)
) -> list[dict[str, Any]]:
    return ops_service.workers(redis_client)


@router.get("/overview")
def overview(
    user: CurrentUser,
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> dict[str, Any]:
    return ops_service.overview(db, redis_client, user.id, hours)


metrics_router = APIRouter(tags=["ops"])


@metrics_router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """Prometheus scrape endpoint.

    With METRICS_TOKEN set, requires ``Authorization: Bearer <token>``. Without
    it, the endpoint is open in development and disabled (404) in production.
    """
    settings = get_settings()
    if settings.metrics_token:
        if request.headers.get("authorization") != f"Bearer {settings.metrics_token}":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    elif settings.app_env == "production":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return metrics_response()
