"""Model routing stats endpoints (UCB dashboard)."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.authz import CurrentUser, owned_workflow_ids
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.schemas.routing import RoutingStatResponse
from app.services import model_catalog, routing_service

router = APIRouter(tags=["routing"])


@router.get("/models")
def list_models(user: CurrentUser) -> dict:
    """Configured model roles and provider availability (no secrets)."""
    return model_catalog.catalog()


@router.get("/models/capabilities")
def model_capabilities(user: CurrentUser, redis_client=Depends(get_redis)) -> dict:  # noqa: ANN001
    """What the live workers can actually run: models and local processors,
    per capability, verified by recorded probes (docs/multimodal)."""
    return model_catalog.capabilities(redis_client)


@router.get("/routing/stats", response_model=list[RoutingStatResponse])
def list_routing_stats(
    workflow_id: uuid.UUID | None = Query(default=None),
    workflow_version_id: uuid.UUID | None = Query(default=None),
    node_id: str | None = Query(default=None),
    route_key: str | None = Query(default=None),
    *,
    user: CurrentUser,
    db: Session = Depends(get_db),
) -> list[RoutingStatResponse]:
    return routing_service.list_stats(
        db,
        workflow_id=workflow_id,
        workflow_version_id=workflow_version_id,
        node_id=node_id,
        route_key=route_key,
        workflow_ids=owned_workflow_ids(user),
    )


@router.get("/routing/stats/{route_key}", response_model=list[RoutingStatResponse])
def get_routing_stats_for_route(
    route_key: str, user: CurrentUser, db: Session = Depends(get_db)
) -> list[RoutingStatResponse]:
    return routing_service.get_stats_for_route(db, route_key, owned_workflow_ids(user))


@router.post("/routing/stats/reset")
def reset_routing_stats(user: CurrentUser, db: Session = Depends(get_db)) -> dict[str, int]:
    """Clear routing stats for the caller's workflows only."""
    deleted = routing_service.reset_stats(db, owned_workflow_ids(user))
    return {"deleted": deleted}
