"""Business logic for creating and reading workflow runs.

This milestone only creates a run record and enqueues a job. The worker
(Milestone 6) consumes the job and executes the workflow.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import redis
from fastapi import BackgroundTasks
from sqlalchemy import func, literal, select, text
from sqlalchemy.orm import Session

from app.services import quota_service
from app.services.artifact_service import check_artifact_modalities, validate_run_artifacts
from app.config import get_settings
from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow
from app.db.repositories.run_repository import RunRepository
from app.db.repositories.workflow_repository import WorkflowRepository
from app.schemas.run import (
    NodeExecutionResponse,
    RunBudget,
    RunConfig,
    WorkflowRunCreate,
    WorkflowRunResponse,
)
from app.services.exceptions import (
    InvalidRunStateError,
    QueueFullError,
    RunNotFoundError,
    WorkflowNotFoundError,
    WorkflowNotReadyError,
)

logger = logging.getLogger(__name__)


def _budget(run: WorkflowRun) -> RunBudget | None:
    """Combine configured limits with the worker's latest ledger snapshot."""
    cfg = run.run_config_json or {}
    snap = run.budget_json or {}
    if not cfg and not snap:
        return None
    limit_usd = snap.get("limit_usd", cfg.get("max_cost_usd"))
    limit_tokens = snap.get("limit_tokens", cfg.get("max_tokens"))
    consumed_usd = float(snap.get("consumed_usd") or 0.0)
    consumed_tokens = int(snap.get("consumed_tokens") or 0)
    reserved_usd = float(snap.get("reserved_usd") or 0.0)
    ratios = []
    if limit_usd:
        ratios.append(consumed_usd / float(limit_usd))
    if limit_tokens:
        ratios.append(consumed_tokens / float(limit_tokens))
    return RunBudget(
        limit_usd=float(limit_usd) if limit_usd is not None else None,
        consumed_usd=consumed_usd,
        remaining_usd=(
            max(0.0, float(limit_usd) - consumed_usd - reserved_usd)
            if limit_usd is not None
            else None
        ),
        limit_tokens=int(limit_tokens) if limit_tokens is not None else None,
        consumed_tokens=consumed_tokens,
        remaining_tokens=(
            max(0, int(limit_tokens) - consumed_tokens)
            if limit_tokens is not None
            else None
        ),
        reserved_usd=reserved_usd,
        overrun_usd=float(snap.get("overrun_usd") or 0.0),
        utilization=round(max(ratios), 6) if ratios else None,
        cost_sources=list(snap.get("cost_sources") or []),
    )


def _to_response(run: WorkflowRun) -> WorkflowRunResponse:
    return WorkflowRunResponse(
        id=run.id,
        workflow_id=run.workflow_id,
        workflow_version_id=run.workflow_version_id,
        status=run.status,
        replay_of_run_id=run.replay_of_run_id,
        input=run.input_json or {},
        output=run.output_json,
        error_message=run.error_message,
        total_latency_ms=run.total_latency_ms,
        total_input_tokens=run.total_input_tokens,
        total_output_tokens=run.total_output_tokens,
        estimated_cost_usd=(
            float(run.estimated_cost_usd) if run.estimated_cost_usd is not None else None
        ),
        termination_reason=run.termination_reason,
        run_config=run.run_config_json,
        budget=_budget(run),
        attempt_count=run.attempt_count or 0,
        recovered=(run.attempt_count or 0) > 1,
        lease_owner=run.lease_owner,
        lease_expires_at=run.lease_expires_at,
        last_heartbeat_at=run.last_heartbeat_at,
        dispatched_at=run.dispatched_at,
        cancel_requested_at=run.cancel_requested_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _resolve_run_config(run_config: RunConfig | None) -> dict[str, float | int | None]:
    settings = get_settings()
    rc = run_config or RunConfig()
    return {
        "max_concurrency": (
            rc.max_concurrency
            if rc.max_concurrency is not None
            else settings.default_run_concurrency
        ),
        "max_tokens": rc.max_tokens,
        "max_steps": rc.max_steps if rc.max_steps is not None else settings.default_max_steps,
        "max_cost_usd": (
            rc.max_cost_usd if rc.max_cost_usd is not None else settings.default_max_cost_usd
        ),
        "max_runtime_seconds": (
            rc.max_runtime_seconds
            if rc.max_runtime_seconds is not None
            else settings.default_max_runtime_seconds
        ),
    }


def _dispatch_run(
    db: Session,
    redis_client: redis.Redis,
    run: WorkflowRun,
    run_config: dict[str, float | int],
    background_tasks: BackgroundTasks | None,
) -> None:
    """Either enqueue the run for the worker, or execute it in-process (hosted demo).

    - WORKER_ENABLED=true (local/full stack): push a job to Redis for the worker.
    - WORKER_ENABLED=false + HOSTED_DEMO_EXECUTION=true: run a short mock execution
      in a FastAPI background task (no separate worker needed).
    """
    settings = get_settings()

    if not settings.worker_enabled and settings.hosted_demo_execution:
        # Import lazily to avoid a heavy import at module load.
        from app.services.demo_executor import execute_demo_run

        if background_tasks is not None:
            background_tasks.add_task(execute_demo_run, run.id)
        else:
            # No background-task context (e.g. called directly): run inline.
            execute_demo_run(run.id)
        return

    from app.services import run_lanes

    lane = run_lanes.classify(db, run.workflow_id)
    job = {
        "run_id": str(run.id),
        "workflow_id": str(run.workflow_id),
        "workflow_version_id": str(run.workflow_version_id),
        "input": run.input_json or {},
        "run_config": run_config,
        "created_at": run.created_at.isoformat(),
        "lane": lane,
    }
    # Transactional outbox: the run row is already committed with
    # dispatched_at=NULL. If XADD fails (or this process dies before the stamp
    # below), the worker's outbox sweeper publishes the run later.
    try:
        redis_client.xadd(run_lanes.stream_for(lane), {"job": json.dumps(job)})
    except Exception:  # noqa: BLE001 - dispatch is recovered by the sweeper
        logger.warning("XADD failed for run %s; left for outbox sweeper", run.id, exc_info=True)
        return
    run.dispatched_at = datetime.now(timezone.utc)
    db.commit()


# Arbitrary constant: serializes admission decisions across API replicas.
_ADMISSION_LOCK_KEY = 7_412_031_001
_ACTIVE = ("queued", "running")


def _graph_of(db: Session, version_id: uuid.UUID | None) -> dict[str, Any] | None:
    from app.db.models.workflow import WorkflowVersion

    version = db.get(WorkflowVersion, version_id) if version_id else None
    return version.graph_json if version is not None else None


def _admit(db: Session, workflow_id: uuid.UUID, owner_id: uuid.UUID | None = None) -> None:
    """Atomic admission control.

    A transaction-scoped advisory lock serializes the count-then-insert, so two
    concurrent requests cannot both take the last slot. The lock is released
    when the caller commits the new run.
    """
    settings = get_settings()
    # The lock must be its own statement: under READ COMMITTED a statement's
    # snapshot is taken when it starts, so counts read in the same statement
    # that waited for the lock could miss the previous holder's committed run.
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADMISSION_LOCK_KEY})
    # All three scopes in one round trip. Fewer statements inside the lock
    # shortens how long it is held (Phase 24: under load, every round trip
    # inside it also waits for the API process's GIL; docs/scalability.md).
    active = WorkflowRun.status.in_(_ACTIVE)
    depth, per_wf, per_user = db.execute(
        select(
            func.count(),
            func.count().filter(WorkflowRun.workflow_id == workflow_id),
            func.count().filter(Workflow.owner_id == owner_id) if owner_id is not None
            else literal(0),
        )
        .select_from(WorkflowRun)
        .join(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .where(active)
    ).one()
    if depth >= settings.max_inflight_runs:
        raise QueueFullError(
            "global", depth, settings.max_inflight_runs, settings.admission_retry_after_seconds
        )
    if per_wf >= settings.max_active_runs_per_workflow:
        raise QueueFullError(
            "workflow",
            per_wf,
            settings.max_active_runs_per_workflow,
            settings.admission_retry_after_seconds,
        )
    # Per-user quota: one tenant cannot occupy the whole queue.
    if owner_id is not None and per_user >= settings.max_active_runs_per_user:
        raise QueueFullError(
            "user",
            per_user,
            settings.max_active_runs_per_user,
            settings.admission_retry_after_seconds,
        )


def create_run(
    db: Session,
    redis_client: redis.Redis,
    workflow_id: uuid.UUID,
    data: WorkflowRunCreate,
    background_tasks: BackgroundTasks | None = None,
) -> WorkflowRunResponse:
    workflow = WorkflowRepository(db).get(workflow_id)
    if workflow is None:
        raise WorkflowNotFoundError(str(workflow_id))
    if workflow.current_version_id is None:
        raise WorkflowNotReadyError(str(workflow_id))

    # Artifacts named in the input must be the owner's, ready and still stored.
    validate_run_artifacts(db, workflow.owner_id, data.input)
    check_artifact_modalities(db, workflow.owner_id, data.input, _graph_of(db, workflow.current_version_id))
    _admit(db, workflow.id, workflow.owner_id)
    quota_service.charge_new_run(db, workflow.owner_id)  # daily run quota (429 when reached)
    run = WorkflowRun(
        workflow_id=workflow.id,
        workflow_version_id=workflow.current_version_id,
        status="queued",
        input_json=data.input or {},
        run_config_json=_resolve_run_config(data.run_config),
    )
    RunRepository(db).add(run)
    db.commit()
    db.refresh(run)

    _dispatch_run(db, redis_client, run, run.run_config_json or {}, background_tasks)

    return _to_response(run)


def get_run(db: Session, run_id: uuid.UUID) -> WorkflowRunResponse:
    run = RunRepository(db).get(run_id)
    if run is None:
        raise RunNotFoundError(str(run_id))
    return _to_response(run)


def replay_run(
    db: Session,
    redis_client: redis.Redis,
    run_id: uuid.UUID,
    background_tasks: BackgroundTasks | None = None,
) -> WorkflowRunResponse:
    """Create a new queued run reusing the original's version and input."""
    repo = RunRepository(db)
    original = repo.get(run_id)
    if original is None:
        raise RunNotFoundError(str(run_id))

    owner = db.scalar(select(Workflow.owner_id).where(Workflow.id == original.workflow_id))
    # A replay reads the same artifacts; one that was deleted or purged since
    # makes the replay impossible, said plainly rather than run without it.
    validate_run_artifacts(db, owner, original.input_json)
    check_artifact_modalities(db, owner, original.input_json, _graph_of(db, original.workflow_version_id))
    _admit(db, original.workflow_id, owner)
    quota_service.charge_new_run(db, owner)  # a replay is a new run
    replay = WorkflowRun(
        workflow_id=original.workflow_id,
        # Replay uses the ORIGINAL version, not the workflow's current version.
        workflow_version_id=original.workflow_version_id,
        status="queued",
        input_json=original.input_json or {},
        replay_of_run_id=original.id,
        # Replays keep the original's limits so comparisons are like-for-like.
        run_config_json=original.run_config_json or _resolve_run_config(None),
    )
    repo.add(replay)
    db.commit()
    db.refresh(replay)

    _dispatch_run(db, redis_client, replay, replay.run_config_json or {}, background_tasks)

    return _to_response(replay)


def list_replays(db: Session, run_id: uuid.UUID) -> list[WorkflowRunResponse]:
    return [_to_response(r) for r in RunRepository(db).list_replays(run_id)]


def list_runs(
    db: Session,
    workflow_id: uuid.UUID | None = None,
    limit: int = 50,
    owner_id: uuid.UUID | None = None,
    before: datetime | None = None,
) -> list[WorkflowRunResponse]:
    runs = RunRepository(db).list_recent(
        workflow_id=workflow_id, limit=limit, owner_id=owner_id, before=before
    )
    return [_to_response(r) for r in runs]


def list_node_executions(db: Session, run_id: uuid.UUID) -> list[NodeExecutionResponse]:
    repo = RunRepository(db)
    if repo.get(run_id) is None:
        raise RunNotFoundError(str(run_id))
    return [
        NodeExecutionResponse(
            node_id=n.node_id,
            node_type=n.node_type,
            invocation_id=n.invocation_id,
            status=n.status,
            attempt_count=n.attempt_count,
            attempts=list(n.attempts_json or []),
            depends_on=list(n.depends_on or []),
            input=n.input_json,
            output=n.output_json,
            error_message=n.error_message,
            input_tokens=n.input_tokens,
            output_tokens=n.output_tokens,
            cost_usd=n.cost_usd,
            latency_ms=n.latency_ms,
            worker_id=n.worker_id,
            fencing_token=n.fencing_token,
            started_at=n.started_at,
            completed_at=n.completed_at,
        )
        for n in repo.list_node_executions(run_id)
    ]


_CANCEL_NOW = text(
    """
    UPDATE workflow_runs
       SET status = 'cancelled', termination_reason = 'cancelled',
           error_message = 'cancelled by user', completed_at = clock_timestamp(),
           cancel_requested_at = clock_timestamp()
     WHERE id = :id AND status IN ('queued', 'needs_reconciliation')
    RETURNING 1
    """
)
_REQUEST_CANCEL = text(
    """
    UPDATE workflow_runs SET cancel_requested_at = coalesce(cancel_requested_at, clock_timestamp())
     WHERE id = :id AND status = 'running'
    RETURNING 1
    """
)


def cancel_run(db: Session, run_id: uuid.UUID) -> WorkflowRunResponse:
    """Queued/paused runs cancel immediately; running runs are signalled.

    The owning worker observes ``cancel_requested_at`` between steps, stops
    in-flight branches at their next check, and records ``cancelled``.
    """
    run = RunRepository(db).get(run_id)
    if run is None:
        raise RunNotFoundError(str(run_id))
    if db.execute(_CANCEL_NOW, {"id": run_id}).first() is None:
        if db.execute(_REQUEST_CANCEL, {"id": run_id}).first() is None:
            db.rollback()
            raise InvalidRunStateError(f"run is {run.status}; cannot cancel")
    db.commit()
    db.refresh(run)
    return _to_response(run)
