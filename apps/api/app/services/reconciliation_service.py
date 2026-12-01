"""Tool catalog, tool receipts, and operator reconciliation of uncertain side effects.

Flow for a run in ``needs_reconciliation``:
  1. GET  /runs/{id}/tool-receipts            -> find receipts with reconciliation=required
  2. operator checks the target system
  3. POST /runs/{id}/tool-receipts/{rid}/resolve {outcome: succeeded|failed}
       succeeded -> the step reuses the recorded result (no second effect)
       failed    -> the step may execute the effect again
  4. POST /runs/{id}/resume                   -> run re-queued; completed steps reused
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow
from app.db.models.tool_receipt import ToolReceipt
from app.schemas.run import WorkflowRunResponse
from app.schemas.tools import ResolveReceiptRequest, ToolCatalogEntry, ToolReceiptResponse
from app.services import run_service
from app.services.exceptions import (
    InvalidRunStateError,
    ReceiptNotFoundError,
    ReceiptNotReconcilableError,
    RunNotFoundError,
)

# Packaged with the API (generated from the worker registry by
# `python -m worker.tools.export_catalog`; a worker test fails on drift).
_CATALOG = Path(__file__).resolve().parents[1] / "data" / "tool_catalog.json"


@lru_cache
def _catalog() -> list[dict[str, Any]]:
    return json.loads(_CATALOG.read_text())["tools"]


def list_tools() -> list[ToolCatalogEntry]:
    return [ToolCatalogEntry(**t) for t in _catalog()]


def known_tool_names() -> set[str]:
    return {t["name"] for t in _catalog()}


def _to_response(r: ToolReceipt) -> ToolReceiptResponse:
    return ToolReceiptResponse(
        id=r.id,
        run_id=r.run_id,
        node_id=r.node_id,
        tool_name=r.tool_name,
        idempotency_key=r.idempotency_key,
        input_fingerprint=r.input_fingerprint,
        input=r.input_json,
        state=r.state,
        result=r.result_json,
        external_receipt_id=r.external_receipt_id,
        attempts=list(r.attempts_json or []),
        error_message=r.error_message,
        reconciliation_state=r.reconciliation_state,
        resolution=r.resolution,
        resolution_note=r.resolution_note,
        resolved_by=r.resolved_by,
        resolved_at=r.resolved_at,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


def _get_run(db: Session, run_id: uuid.UUID) -> WorkflowRun:
    run = db.get(WorkflowRun, run_id)
    if run is None:
        raise RunNotFoundError(str(run_id))
    return run


def list_receipts(db: Session, run_id: uuid.UUID) -> list[ToolReceiptResponse]:
    _get_run(db, run_id)
    rows = db.scalars(
        select(ToolReceipt).where(ToolReceipt.run_id == run_id).order_by(ToolReceipt.created_at)
    ).all()
    return [_to_response(r) for r in rows]


def resolve_receipt(
    db: Session,
    run_id: uuid.UUID,
    receipt_id: uuid.UUID,
    req: ResolveReceiptRequest,
    resolved_by: str = "operator",
) -> ToolReceiptResponse:
    run = _get_run(db, run_id)
    # Audit A-TL-5: only a paused run's receipts may be resolved. While a worker
    # still owns the run, an attempt may be in flight; "it did not happen" could
    # then be false and the resume would duplicate the effect.
    if run.status != "needs_reconciliation":
        raise InvalidRunStateError(f"run is {run.status}; receipts can be resolved only while it is paused")
    rec = db.scalar(
        select(ToolReceipt)
        .where(ToolReceipt.id == receipt_id, ToolReceipt.run_id == run_id)
        .with_for_update()
    )
    if rec is None:
        raise ReceiptNotFoundError(str(receipt_id))
    if rec.reconciliation_state != "required":
        raise ReceiptNotReconcilableError(rec.reconciliation_state)
    rec.reconciliation_state = "resolved"
    rec.resolution = req.outcome
    rec.resolution_note = req.note
    rec.resolved_by = resolved_by
    rec.resolved_at = datetime.now(timezone.utc)
    if req.outcome == "succeeded":
        rec.state = "succeeded"
        rec.result_json = req.result or rec.result_json or {"resolved_by_operator": True}
    else:
        rec.state = "failed"
    rec.attempts_json = [
        *(rec.attempts_json or []),
        {"at": rec.resolved_at.isoformat(), "status": f"resolved_{req.outcome}", "by": resolved_by},
    ]
    db.commit()
    db.refresh(rec)
    return _to_response(rec)


def resume_run(
    db: Session, redis_client: redis.Redis, run_id: uuid.UUID
) -> WorkflowRunResponse:
    """needs_reconciliation -> queued, once every required receipt is resolved."""
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.id == run_id).with_for_update())
    if run is None:
        raise RunNotFoundError(str(run_id))
    if run.status != "needs_reconciliation":
        raise InvalidRunStateError(f"run is {run.status}, not needs_reconciliation")
    pending = db.scalar(
        select(ToolReceipt.id).where(
            ToolReceipt.run_id == run_id, ToolReceipt.reconciliation_state == "required"
        )
    )
    if pending is not None:
        raise InvalidRunStateError("resolve all receipts requiring reconciliation first")
    # Audit A-SEC-7: a resume re-enters the queue, so it passes the same
    # admission control as a new run (global / workflow / user caps).
    owner = db.scalar(select(Workflow.owner_id).where(Workflow.id == run.workflow_id))
    run_service._admit(db, run.workflow_id, owner)
    run.status = "queued"
    # Resuming is a later, explicit decision: an older cancel request must not
    # cancel the resumed run immediately (audit A-DX-7).
    run.cancel_requested_at = None
    run.termination_reason = None
    run.error_message = None
    run.dispatched_at = None
    db.commit()
    run_service._dispatch_run(db, redis_client, run, run.run_config_json or {}, None)
    db.refresh(run)
    return run_service._to_response(run)
