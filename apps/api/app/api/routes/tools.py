"""Tool catalog, tool receipts, and reconciliation endpoints."""

import uuid

import redis
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.authz import CurrentUser, require_run
from app.core import trace_fields
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.schemas.run import WorkflowRunResponse
from app.schemas.tools import ResolveReceiptRequest, ToolCatalogEntry, ToolReceiptResponse
from app.services import reconciliation_service as svc
from app.api.routes.runs import _queue_full
from app.services.exceptions import (
    InvalidResolutionError,
    InvalidRunStateError,
    QueueFullError,
    ReceiptNotFoundError,
    ReceiptNotReconcilableError,
    RunNotFoundError,
)

router = APIRouter(tags=["tools"])


def _for_viewer(r: ToolReceiptResponse, admin: bool) -> ToolReceiptResponse:
    """Worker ids name hosts and pids: owners get the random suffix (as in
    the trace and checkpoint APIs, Phase 20)."""
    if admin:
        return r
    attempts = [{**a, "worker_id": trace_fields.opaque(a.get("worker_id"))} if isinstance(a, dict) and "worker_id" in a
                else a for a in r.attempts]
    return r.model_copy(update={"attempts": attempts})


def _404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")


@router.get("/tools", response_model=list[ToolCatalogEntry])
def list_tools(user: CurrentUser) -> list[ToolCatalogEntry]:
    return svc.list_tools(user.id)


@router.get("/runs/{run_id}/tool-receipts", response_model=list[ToolReceiptResponse])
def list_receipts(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> list[ToolReceiptResponse]:
    require_run(db, user, run_id)
    try:
        receipts = svc.list_receipts(db, run_id)
    except RunNotFoundError:
        raise _404()
    return [_for_viewer(r, user.role == "admin") for r in receipts]


@router.post(
    "/runs/{run_id}/tool-receipts/{receipt_id}/resolve", response_model=ToolReceiptResponse
)
def resolve_receipt(
    run_id: uuid.UUID,
    receipt_id: uuid.UUID,
    payload: ResolveReceiptRequest,
    user: CurrentUser,
    db: Session = Depends(get_db),
) -> ToolReceiptResponse:
    require_run(db, user, run_id)
    try:
        receipt = svc.resolve_receipt(db, run_id, receipt_id, payload, resolved_by=user.email)
    except RunNotFoundError:
        raise _404()
    except ReceiptNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")
    except ReceiptNotReconcilableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Receipt does not require reconciliation (state: {exc})",
        )
    except InvalidRunStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except InvalidResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return _for_viewer(receipt, user.role == "admin")


@router.post("/runs/{run_id}/resume", response_model=WorkflowRunResponse)
def resume_run(
    run_id: uuid.UUID,
    user: CurrentUser,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> WorkflowRunResponse:
    require_run(db, user, run_id)
    try:
        return svc.resume_run(db, redis_client, run_id)
    except RunNotFoundError:
        raise _404()
    except InvalidRunStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except QueueFullError as exc:
        db.rollback()
        raise _queue_full(exc)
