"""Usage tracking and billing endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_trace_store
from app.api.authz import CurrentUser, owned_workflow_ids
from app.db.postgres import get_db
from app.db.trace_store import TraceStore
from app.schemas.usage import (
    BillingStatusResponse,
    CheckoutSessionResponse,
    UsageEventResponse,
    UsageSummaryResponse,
)
from app.services import billing_service, usage_service

router = APIRouter(tags=["usage"])


@router.get("/usage/events", response_model=list[UsageEventResponse])
def list_usage_events(
    run_id: uuid.UUID | None = Query(default=None),
    workflow_id: uuid.UUID | None = Query(default=None),
    event_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    *,
    user: CurrentUser,
    db: Session = Depends(get_db),
) -> list[UsageEventResponse]:
    return usage_service.list_usage_events(
        db,
        run_id=run_id,
        workflow_id=workflow_id,
        event_type=event_type,
        limit=limit,
        workflow_ids=owned_workflow_ids(user),
    )


@router.get("/usage/summary", response_model=UsageSummaryResponse)
def get_usage_summary(user: CurrentUser, db: Session = Depends(get_db)) -> UsageSummaryResponse:
    return usage_service.get_usage_summary(db, owned_workflow_ids(user))


@router.post("/usage/backfill")
def backfill_usage(
    user: CurrentUser,
    db: Session = Depends(get_db),
    store: TraceStore = Depends(get_trace_store),
) -> dict[str, int]:
    inserted = usage_service.backfill(db, store, owned_workflow_ids(user))
    return {"inserted": inserted}


@router.get("/billing/status", response_model=BillingStatusResponse)
def billing_status(user: CurrentUser) -> BillingStatusResponse:
    return billing_service.get_billing_status()


@router.post("/billing/create-checkout-session", response_model=CheckoutSessionResponse)
def create_checkout_session(user: CurrentUser) -> CheckoutSessionResponse:
    return billing_service.create_checkout_session()


@router.get("/usage/quotas")
def quota_status(user: CurrentUser, db: Session = Depends(get_db)) -> dict:
    """Today's quota use and limits (per user and platform-wide), reset time,
    BYOK estimated spend, and what to do when a quota runs out."""
    from app.services import quota_service

    return quota_service.status(db, user.id)
