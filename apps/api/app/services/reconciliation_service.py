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
from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models.run import WorkflowRun
from app.db.models.workflow import Workflow
from app.db.models.tool_receipt import ToolReceipt
from app.schemas.run import WorkflowRunResponse
from app.schemas.tools import ResolveReceiptRequest, ToolCatalogEntry, ToolReceiptResponse
from app.services import run_service
from app.services.exceptions import (
    InvalidResolutionError,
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
    """Built-in tools, plus this deployment's connector tools when
    TOOL_CATALOG_EXTRA names a catalog exported by the worker from the same
    integrations file (``python -m worker.tools.export_catalog --integrations``)."""
    tools = json.loads(_CATALOG.read_text())["tools"]
    extra = get_settings().tool_catalog_extra
    if extra:
        names = {t["name"] for t in tools}
        tools = tools + [t for t in json.loads(Path(extra).read_text())["tools"] if t["name"] not in names]
    return tools


def _usable_by(entry: dict[str, Any], owner_id: uuid.UUID | None) -> bool:
    """Connector tools may be restricted to some accounts (``allowed_owners``)."""
    allowed = entry.get("allowed_owners")
    return allowed is None or (owner_id is not None and str(owner_id) in allowed)


def list_tools(owner_id: uuid.UUID | None = None) -> list[ToolCatalogEntry]:
    # allowed_owners itself is not part of the response (other accounts' ids).
    return [ToolCatalogEntry(**t) for t in _catalog() if _usable_by(t, owner_id)]


def _output_schema(tool_name: str) -> dict[str, Any] | None:
    return next((t.get("output_schema") for t in _catalog() if t["name"] == tool_name), None)


def _check_observed_result(tool_name: str, result: dict[str, Any] | None) -> None:
    """The result an operator records must be one the tool could have returned.

    Before Phase 23 a missing result became ``{"resolved_by_operator": true}``.
    Resuming then failed output validation, and the run ended "failed" after
    the operator had confirmed the effect happened.
    """
    schema = _output_schema(tool_name)
    if not schema or not schema.get("required"):
        return
    problems = sorted(e.message for e in Draft202012Validator(schema).iter_errors(result or {}))
    if problems:
        raise InvalidResolutionError(
            f"{tool_name}: record the result observed in the target system ({'; '.join(problems)})."
        )


def known_tool_names(owner_id: uuid.UUID | None = None) -> set[str]:
    return {t["name"] for t in _catalog() if _usable_by(t, owner_id)}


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
    observed = req.result if req.result is not None else rec.result_json
    if req.outcome == "succeeded":
        _check_observed_result(rec.tool_name, observed)
    rec.reconciliation_state = "resolved"
    rec.resolution = req.outcome
    rec.resolution_note = req.note
    rec.resolved_by = resolved_by
    rec.resolved_at = datetime.now(timezone.utc)
    if req.outcome == "succeeded":
        rec.state = "succeeded"
        rec.result_json = observed if observed is not None else {"resolved_by_operator": True}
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
