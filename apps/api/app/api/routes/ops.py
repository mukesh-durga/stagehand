"""Operational endpoints (queue saturation; expanded in the observability phase)."""

from typing import Any

import redis
from fastapi import APIRouter, Depends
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
