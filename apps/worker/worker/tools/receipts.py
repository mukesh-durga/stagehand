"""Receipt-guarded execution of side-effecting tools.

The logical identity of a tool invocation is ``(run_id, node_id, call_index)``.
Its idempotency key is derived from that identity only (never from worker or
attempt numbers), so every retry, recovery and duplicate delivery of the same
step maps to the same ``tool_receipts`` row (unique on ``idempotency_key``).

Guarantees by tool class (see ``tools.base``):

* transactional — the effect and its ``succeeded`` receipt commit in ONE fenced
  transaction. A crash before commit leaves neither; after commit the receipt is
  found and the stored result is reused. Concurrent executors serialize on the
  receipt row lock. => exactly-once effect within Postgres.
* key — the stable key is sent to the target, which deduplicates; repeats after
  an unknown outcome are safe by the target's contract.
* lookup — an unknown outcome is resolved by asking the target
  (``tool.reconcile``) before deciding to execute again. Every attempt records
  a deadline that the target enforces (``ToolContext.deadline_ms``); a lookup
  is only trusted after the previous attempt's deadline plus a clock-skew
  margin, because before that the attempt may still be in flight and a
  negative answer would be premature (audit A-TL-7).
* none — an unknown outcome (crash mid-call, lost response, timeout) is NOT
  retried. The receipt becomes ``unknown`` / reconciliation ``required`` and the
  run moves to ``needs_reconciliation`` until a human resolves it.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from worker.engine.errors import IdempotencyConflictError, ReconciliationRequiredError
from worker.config import get_settings
from worker.engine.run_store import Lease, RunStore
from worker.integrations.errors import InFlightAttemptError
from worker.models import ToolReceipt
from worker.tools.base import (
    Tool,
    ToolAmbiguousError,
    ToolContext,
    ToolExecutionError,
    ToolTransientError,
)


_QUERY_CANCELED = "57014"  # Postgres SQLSTATE for statement_timeout / cancel


def idempotency_key(run_id: str, node_id: str, call_index: int = 0) -> str:
    return f"stagehand:{run_id}:{node_id}:{call_index}"


def fingerprint(data: Any) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock_receipt(
    db: Session, *, key: str, run_id: str, node_id: str, tool: Tool, fp: str,
    tool_input: dict[str, Any], lease: Lease,
) -> tuple[ToolReceipt, bool]:
    """Get-or-create the receipt row and lock it FOR UPDATE. Returns (row, created)."""
    inserted = db.execute(
        insert(ToolReceipt)
        .values(
            idempotency_key=key,
            run_id=run_id,
            node_id=node_id,
            invocation_id=key.removeprefix("stagehand:"),
            tool_name=tool.name,
            input_fingerprint=fp,
            input_json=tool_input,
            state="started",
            attempts_json=[],
            reconciliation_state="not_required",
            fencing_token=lease.fencing_token,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(ToolReceipt.id)
    ).first()
    row = db.scalar(
        select(ToolReceipt).where(ToolReceipt.idempotency_key == key).with_for_update()
    )
    return row, inserted is not None


def _attempt(row: ToolReceipt, lease: Lease, status: str, error: str | None = None,
             deadline_ms: int | None = None) -> None:
    entry = {
        "at": _now_iso(),
        "worker_id": lease.worker_id,
        "fencing_token": lease.fencing_token,
        "status": status,
    }
    if error:
        entry["error"] = error[:500]
    if deadline_ms is not None:
        entry["deadline_ms"] = deadline_ms
    row.attempts_json = [*(row.attempts_json or []), entry]
    row.fencing_token = lease.fencing_token


def _now_ms() -> int:
    return int(time.time() * 1000)


def _new_deadline(tool: Tool) -> int:
    return _now_ms() + int(tool.request_timeout_ms or tool.timeout_ms)


def _in_flight_until(row: ToolReceipt, tool: Tool) -> int:
    """Latest time (epoch ms) a previous attempt could still reach the target."""
    latest = 0
    for entry in row.attempts_json or []:
        if entry.get("deadline_ms"):
            latest = max(latest, int(entry["deadline_ms"]))
        elif entry.get("status") == "started" and entry.get("at"):
            # Recorded before deadlines existed: assume the full timeout.
            started = datetime.fromisoformat(entry["at"]).timestamp() * 1000
            latest = max(latest, int(started) + int(tool.timeout_ms))
    return latest


def _require_reconciliation(row: ToolReceipt, reason: str) -> None:
    row.state = "unknown"
    row.reconciliation_state = "required"
    row.error_message = reason[:1000]


class GuardResult:
    def __init__(
        self, result: dict[str, Any], *, reused: bool, receipt_id: str, input_changed: bool = False
    ) -> None:
        self.result = result
        self.reused = reused
        self.receipt_id = receipt_id
        # The effect already happened with a different input (an upstream step
        # was re-executed non-deterministically). The recorded result is still
        # returned -- repeating the effect would be worse -- but it is flagged
        # in the trace instead of reused silently (audit A-TL-6).
        self.input_changed = input_changed


def invoke_side_effect(
    tool: Tool,
    tool_input: dict[str, Any],
    *,
    store: RunStore,
    lease: Lease,
    run_id: str,
    node_id: str,
    call_index: int = 0,
) -> GuardResult:
    key = idempotency_key(run_id, node_id, call_index)
    fp = fingerprint(tool_input)
    ctx = ToolContext(
        run_id=run_id,
        node_id=node_id,
        invocation_id=key.removeprefix("stagehand:"),
        idempotency_key=key,
        fencing_token=lease.fencing_token,
        input=tool_input,
    )
    if tool.idempotency == "transactional":
        return _transactional(tool, tool_input, ctx, store, lease, fp)
    return _external(tool, tool_input, ctx, store, lease, fp)


def _transactional(
    tool: Tool, tool_input: dict[str, Any], ctx: ToolContext, store: RunStore, lease: Lease, fp: str
) -> GuardResult:
    def tx(db: Session) -> GuardResult:
        # Bound every statement of this transaction (the call runs inline, not
        # in a timed thread: see tool_node.run_tool_call and audit A-TL-4).
        db.execute(text(f"SET LOCAL statement_timeout = {int(tool.timeout_ms)}"))
        row, _created = _lock_receipt(
            db, key=ctx.idempotency_key, run_id=ctx.run_id, node_id=ctx.node_id,
            tool=tool, fp=fp, tool_input=tool_input, lease=lease,
        )
        if row.state == "succeeded":
            return GuardResult(row.result_json or {}, reused=True, receipt_id=str(row.id),
                               input_changed=row.input_fingerprint != fp)
        if row.input_fingerprint != fp:
            raise IdempotencyConflictError(
                f"{tool.name}: invocation {ctx.invocation_id} retried with different input"
            )
        ctx.transaction = db
        result = tool.validate_output(tool.execute_effect(tool_input, ctx))
        row.state = "succeeded"
        row.result_json = result
        row.external_receipt_id = str(result.get("ticket_id") or result.get("id") or "") or None
        _attempt(row, lease, "succeeded")
        return GuardResult(result, reused=False, receipt_id=str(row.id))

    # Effect + receipt + fence commit atomically, or not at all.
    try:
        return store.run_fenced(lease, tx)
    except DBAPIError as exc:
        orig = getattr(exc, "orig", None)
        if (getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)) == _QUERY_CANCELED:
            # statement_timeout fired: the whole transaction rolled back, so the
            # effect definitely did not happen. Safe to retry.
            raise ToolTransientError(
                f"{tool.name}: timed out after {tool.timeout_ms}ms; rolled back, no effect"
            ) from exc
        raise


def _external(
    tool: Tool, tool_input: dict[str, Any], ctx: ToolContext, store: RunStore, lease: Lease, fp: str
) -> GuardResult:
    # Phase A: claim the invocation (or discover a prior outcome).
    def claim(db: Session) -> tuple[str, Any]:
        row, created = _lock_receipt(
            db, key=ctx.idempotency_key, run_id=ctx.run_id, node_id=ctx.node_id,
            tool=tool, fp=fp, tool_input=tool_input, lease=lease,
        )
        rid = str(row.id)
        if row.state == "succeeded":
            return "reuse", GuardResult(row.result_json or {}, reused=True, receipt_id=rid,
                                        input_changed=row.input_fingerprint != fp)
        if row.reconciliation_state == "required":
            return "blocked", (rid, row.error_message or "awaiting reconciliation")
        if created or row.state == "failed":
            # New, or a previous attempt definitely had no effect (incl. an
            # operator resolving it as failed): safe to execute.
            row.state = "started"
            deadline = _new_deadline(tool)
            _attempt(row, lease, "started", deadline_ms=deadline)
            return "execute", (rid, deadline)
        # state started/unknown: a previous attempt's outcome is unknown.
        if row.input_fingerprint != fp:
            _require_reconciliation(row, "input changed while a prior attempt's outcome is unknown")
            return "blocked", (rid, row.error_message)
        if tool.idempotency == "key":
            deadline = _new_deadline(tool)
            _attempt(row, lease, "started", deadline_ms=deadline)
            return "execute", (rid, deadline)  # target deduplicates by our key
        if tool.reconciliation == "lookup":
            wait_ms = _in_flight_until(row, tool) + get_settings().integration_clock_skew_ms - _now_ms()
            if wait_ms > 0:
                return "wait", (rid, wait_ms)
            return "lookup", rid
        _require_reconciliation(
            row, "a previous attempt may have performed this side effect (outcome unknown)"
        )
        return "blocked", (rid, row.error_message)

    action, payload = store.run_fenced(lease, claim)
    if action == "reuse":
        # A recorded result may predate output validation (see Phase B below).
        tool.validate_output(payload.result)
        return payload
    if action == "blocked":
        rid, reason = payload
        raise ReconciliationRequiredError(
            f"{tool.name}: {reason}", receipt_id=rid, tool_name=tool.name
        )
    if action == "wait":
        rid, wait_ms = payload
        raise InFlightAttemptError(
            f"{tool.name}: a previous attempt may still reach the target for {wait_ms} ms; "
            "looking up after its deadline", retry_after_s=wait_ms / 1000)

    if action == "lookup":
        rid = payload
        found = tool.reconcile(ctx)
        if found is not None:
            _settle(store, lease, ctx.idempotency_key, "succeeded", result=found)
            return GuardResult(found, reused=True, receipt_id=rid)
        deadline = _new_deadline(tool)
        _settle(store, lease, ctx.idempotency_key, "started", deadline_ms=deadline)
    else:
        rid, deadline = payload
    ctx.deadline_ms = deadline

    # Phase B: perform the external call outside any DB transaction.
    try:
        raw = tool.execute_effect(tool_input, ctx)
    except (ToolTransientError, ToolExecutionError) as exc:
        # Definitely no effect: record and let the retry policy decide.
        _settle(store, lease, ctx.idempotency_key, "failed", error=str(exc))
        raise
    except Exception as exc:  # ambiguous: timeout, lost response, unknown error
        if tool.idempotency == "key" or tool.reconciliation == "lookup":
            _settle(store, lease, ctx.idempotency_key, "unknown", error=str(exc))
            raise ToolTransientError(f"{tool.name}: outcome unknown, safe to retry: {exc}") from exc
        _settle(store, lease, ctx.idempotency_key, "unknown", error=str(exc), reconcile=True)
        kind = "lost response" if isinstance(exc, ToolAmbiguousError) else type(exc).__name__
        raise ReconciliationRequiredError(
            f"{tool.name}: outcome unknown ({kind}); not retried automatically",
            receipt_id=rid,
            tool_name=tool.name,
        ) from exc

    # The call returned, so the effect happened. Record that BEFORE validating
    # the response: a malformed response used to be recorded as "failed" (= no
    # effect), which made the effect safe to re-send on recovery (audit A-TL-1).
    stored = raw if isinstance(raw, dict) else {"_unvalidated": str(raw)[:2000]}
    _settle(store, lease, ctx.idempotency_key, "succeeded", result=stored)
    result = tool.validate_output(raw)  # may raise: the node fails, the effect is not repeated
    return GuardResult(result, reused=False, receipt_id=rid)


def _settle(
    store: RunStore,
    lease: Lease,
    key: str,
    state: str,
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    reconcile: bool = False,
    deadline_ms: int | None = None,
) -> None:
    def tx(db: Session) -> None:
        row = db.scalar(
            select(ToolReceipt).where(ToolReceipt.idempotency_key == key).with_for_update()
        )
        row.state = state
        if result is not None:
            row.result_json = result
        if error is not None:
            row.error_message = error[:1000]
        if reconcile:
            row.reconciliation_state = "required"
        _attempt(row, lease, state, error, deadline_ms=deadline_ms)

    store.run_fenced(lease, tx)
