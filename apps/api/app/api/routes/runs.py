"""Workflow run creation and retrieval endpoints."""

import uuid
from datetime import datetime

import redis
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.services.artifact_service import ArtifactReferenceError
from app.core import trace_fields
from app.api.authz import CurrentUser, require_run, require_workflow
from app.api.deps import get_trace_store
from app.core.hardening import eval_rate_limit, run_rate_limit
from app.db.postgres import get_db
from app.db.redis import get_redis
from app.db.trace_store import TraceStore
from app.schemas.diff import RunDiffResponse
from app.schemas.eval import EvalRequest, EvalResultResponse
from app.schemas.run import NodeExecutionResponse, WorkflowRunCreate, WorkflowRunResponse
from app.schemas.trace import TraceEventResponse
from app.services import diff_service, eval_service, run_service, trace_service
from app.services.judge import JudgeNotConfiguredError, JudgeUnavailableError
from app.services.exceptions import (
    InvalidRunStateError,
    QueueFullError,
    RunNotEvaluatableError,
    RunNotFoundError,
    UnknownEvalTypeError,
    WorkflowNotFoundError,
    WorkflowNotReadyError,
)

router = APIRouter(tags=["runs"])


def _queue_full(exc: QueueFullError) -> HTTPException:
    """429 with machine-readable retry guidance."""
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "error": "queue_full",
            "scope": exc.scope,
            "depth": exc.depth,
            "capacity": exc.capacity,
            "retry_after_seconds": exc.retry_after,
            "message": f"Run capacity reached ({exc.scope}); retry after {exc.retry_after}s.",
        },
        headers={"Retry-After": str(exc.retry_after)},
    )


@router.post(
    "/workflows/{workflow_id}/run",
    response_model=WorkflowRunResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(run_rate_limit)],
)
def create_run(
    workflow_id: uuid.UUID,
    payload: WorkflowRunCreate,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> WorkflowRunResponse:
    require_workflow(db, user, workflow_id)
    try:
        return run_service.create_run(
            db, redis_client, workflow_id, payload, background_tasks=background_tasks
        )
    except WorkflowNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    except ArtifactReferenceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except WorkflowNotReadyError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workflow has no saved version to run",
        )
    except QueueFullError as exc:
        raise _queue_full(exc)


@router.get("/runs", response_model=list[WorkflowRunResponse])
def list_runs(
    user: CurrentUser,
    workflow_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    before: datetime | None = Query(default=None, description="cursor: created_at of the last item seen"),
    db: Session = Depends(get_db),
) -> list[WorkflowRunResponse]:
    return run_service.list_runs(
        db, workflow_id=workflow_id, owner_id=user.id, limit=limit, before=before
    )


@router.get("/runs/{run_id}", response_model=WorkflowRunResponse)
def get_run(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> WorkflowRunResponse:
    require_run(db, user, run_id)
    try:
        return run_service.get_run(db, run_id)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")


@router.post(
    "/runs/{run_id}/replay",
    response_model=WorkflowRunResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(run_rate_limit)],
)
def replay_run(
    run_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis),
) -> WorkflowRunResponse:
    require_run(db, user, run_id)
    try:
        return run_service.replay_run(db, redis_client, run_id, background_tasks=background_tasks)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    except ArtifactReferenceError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"cannot replay: {exc}")
    except QueueFullError as exc:
        raise _queue_full(exc)


@router.get("/runs/{run_id}/replays", response_model=list[WorkflowRunResponse])
def list_replays(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> list[WorkflowRunResponse]:
    require_run(db, user, run_id)
    return run_service.list_replays(db, run_id)


@router.get("/runs/{run_id}/diff/{other_run_id}", response_model=RunDiffResponse)
def diff_runs(
    run_id: uuid.UUID,
    other_run_id: uuid.UUID,
    user: CurrentUser,
    db: Session = Depends(get_db),
    store: TraceStore = Depends(get_trace_store),
) -> RunDiffResponse:
    require_run(db, user, run_id)
    require_run(db, user, other_run_id)
    try:
        return diff_service.diff_runs(db, store, run_id, other_run_id)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")


@router.post(
    "/runs/{run_id}/eval",
    response_model=list[EvalResultResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(eval_rate_limit)],
)
def run_eval(
    run_id: uuid.UUID,
    user: CurrentUser,
    payload: EvalRequest | None = None,
    db: Session = Depends(get_db),
    store: TraceStore = Depends(get_trace_store),
) -> list[EvalResultResponse]:
    require_run(db, user, run_id)
    try:
        return eval_service.run_eval(db, store, run_id, payload or EvalRequest())
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    except RunNotEvaluatableError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Run must be completed or failed to evaluate",
        )
    except UnknownEvalTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown eval type: {exc}"
        )
    except JudgeNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except JudgeUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@router.get("/runs/{run_id}/evals", response_model=list[EvalResultResponse])
def list_evals(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> list[EvalResultResponse]:
    require_run(db, user, run_id)
    return eval_service.list_evals(db, run_id)


@router.get("/runs/{run_id}/trace", response_model=list[TraceEventResponse])
def get_run_trace(
    run_id: uuid.UUID,
    user: CurrentUser,
    response: Response,
    limit: int = Query(default=5000, ge=1, le=20000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    store: TraceStore = Depends(get_trace_store),
) -> list[TraceEventResponse]:
    """Ordered, de-duplicated trace, one page at a time.

    ``offset``/``limit`` select a window of the ordered trace. ``X-Trace-Total``
    always carries the full count. ``X-Trace-Truncated: <total>`` is set when
    events remain after this page, which keeps older clients informed.
    """
    require_run(db, user, run_id)
    try:
        events = trace_service.get_run_trace(db, store, run_id)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    total = len(events)
    page = events[offset: offset + limit]
    admin = user.role == "admin"
    response.headers["X-Trace-Total"] = str(total)
    if offset + limit < total:
        response.headers["X-Trace-Truncated"] = str(total)
    return [e.model_copy(update={"metadata_json": trace_fields.for_viewer(e.metadata_json, admin=admin)})
            for e in page]


@router.get("/runs/{run_id}/nodes", response_model=list[NodeExecutionResponse])
def list_node_executions(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> list[NodeExecutionResponse]:
    """Durable step checkpoints: status, attempts, worker, fencing token, usage."""
    require_run(db, user, run_id)
    try:
        nodes = run_service.list_node_executions(db, run_id)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    if user.role != "admin":  # worker ids name hosts and pids: owners get the random suffix
        for n in nodes:
            n.worker_id = trace_fields.opaque(n.worker_id)
            n.attempts = [{**a, "worker_id": trace_fields.opaque(a.get("worker_id"))} if isinstance(a, dict) else a
                          for a in n.attempts]
    return nodes


@router.post("/runs/{run_id}/cancel", response_model=WorkflowRunResponse)
def cancel_run(
    run_id: uuid.UUID, user: CurrentUser, db: Session = Depends(get_db)
) -> WorkflowRunResponse:
    require_run(db, user, run_id)
    try:
        return run_service.cancel_run(db, run_id)
    except RunNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
    except InvalidRunStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
