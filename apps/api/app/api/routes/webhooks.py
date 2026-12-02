"""Inbound webhooks: manage a workflow's endpoint, and receive deliveries."""

from __future__ import annotations

import uuid

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.authz import CurrentUser, require_workflow
from app.api.routes.runs import _queue_full
from app.core.hardening import rate_limit
from app.config import get_settings
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.services import webhook_service
from app.services.exceptions import QueueFullError

router = APIRouter(tags=["webhooks"])
webhook_rate_limit = rate_limit("webhooks", lambda: get_settings().webhook_rate_limit_per_minute)


class WebhookEndpointResponse(BaseModel):
    enabled: bool
    url_path: str | None = None
    secret: str | None = None  # only in the response that creates or rotates it
    rotated: bool = False


class WebhookAcceptedResponse(BaseModel):
    run_id: uuid.UUID
    duplicate: bool


def _disabled(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                         detail={"error": "webhooks_disabled", "message": str(exc)})


@router.get("/workflows/{workflow_id}/webhook", response_model=WebhookEndpointResponse)
def get_webhook(workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> WebhookEndpointResponse:
    require_workflow(db, user, workflow_id)
    endpoint = webhook_service.get_endpoint(db, workflow_id)
    if endpoint is None:
        return WebhookEndpointResponse(enabled=False)
    return WebhookEndpointResponse(enabled=True, url_path=f"/hooks/{endpoint.id}")


@router.post("/workflows/{workflow_id}/webhook", response_model=WebhookEndpointResponse)
def enable_webhook(workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
                   ) -> WebhookEndpointResponse:
    """Enable the endpoint, or rotate its secret. The secret is returned only here."""
    require_workflow(db, user, workflow_id)
    try:
        endpoint, secret, rotated = webhook_service.enable_or_rotate(db, workflow_id)
    except webhook_service.WebhooksDisabledError as exc:
        raise _disabled(exc) from exc
    return WebhookEndpointResponse(enabled=True, url_path=f"/hooks/{endpoint.id}", secret=secret, rotated=rotated)


@router.delete("/workflows/{workflow_id}/webhook", status_code=status.HTTP_204_NO_CONTENT)
def delete_webhook(workflow_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)) -> Response:
    require_workflow(db, user, workflow_id)
    webhook_service.disable(db, workflow_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/hooks/{endpoint_id}", response_model=WebhookAcceptedResponse,
             dependencies=[Depends(webhook_rate_limit)])
async def receive_webhook(endpoint_id: str, request: Request, response: Response,
                          db: Session = Depends(get_db), redis_client: redis.Redis = Depends(get_redis)
                          ) -> WebhookAcceptedResponse:
    limit = get_settings().webhook_max_body_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail={"error": "payload_too_large"})
    body = await request.body()
    h = request.headers
    try:
        accepted = await run_in_threadpool(
            webhook_service.receive, db, redis_client, endpoint_id, event_id=h.get("x-stagehand-event-id", ""),
            timestamp=h.get("x-stagehand-timestamp", ""), signature=h.get("x-stagehand-signature", ""), body=body)
    except webhook_service.WebhookAuthError as exc:
        raise HTTPException(status_code=401, detail={"error": "invalid_signature"}) from exc
    except webhook_service.WebhookPayloadError as exc:
        raise HTTPException(status_code=exc.status, detail={"error": "invalid_payload", "message": str(exc)}) from exc
    except webhook_service.WebhooksDisabledError as exc:
        raise _disabled(exc) from exc
    except QueueFullError as exc:
        raise _queue_full(exc) from exc
    response.status_code = status.HTTP_200_OK if accepted.duplicate else status.HTTP_202_ACCEPTED
    return WebhookAcceptedResponse(run_id=accepted.run_id, duplicate=accepted.duplicate)
