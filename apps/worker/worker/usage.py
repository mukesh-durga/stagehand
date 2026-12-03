"""Record usage events for a completed run (idempotent, best-effort).

Uses the in-memory trace events the orchestrator already emitted, so no extra
ClickHouse query is needed. Mirrors the API's usage_service event shapes.
"""

import logging
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from worker.models import UsageEvent, WorkflowRun

logger = logging.getLogger(__name__)


def charge_class(cost_source: str | None, provider_kind: str | None) -> str:
    """Who pays for one model call. Same rules as the API's
    ``usage_service.charge_class`` (kept in step by tests on both sides)."""
    if cost_source == "simulated":
        return "simulated"
    if cost_source == "local_compute" or provider_kind == "byok_local":
        return "local_free"
    if provider_kind:
        return "your_provider"
    if cost_source == "price_table":
        return "platform_provider"
    return "unknown"


def _build_events(run: WorkflowRun, trace_events: list[Any]) -> list[UsageEvent]:
    events: list[UsageEvent] = []
    model_cost_total = 0.0
    called: dict[str, dict[str, Any]] = {}  # node -> metadata of its latest model_called

    for e in trace_events:
        if e.event_type == "model_called":
            called[str(e.node_id or "")] = dict(e.metadata_json or {})
        if e.event_type == "model_completed":
            # Audit Q-1: the worker wrote these rows with empty metadata, so the
            # usage page's "who pays" split showed every call as unclassified.
            meta = dict(e.metadata_json or {})
            kind = called.get(str(e.node_id or ""), {}).get("provider_kind")
            in_tok = int(e.input_tokens or 0)
            out_tok = int(e.output_tokens or 0)
            cost = float(e.estimated_cost_usd or 0.0)
            model_cost_total += cost
            events.append(
                UsageEvent(
                    run_id=run.id,
                    workflow_id=run.workflow_id,
                    workflow_version_id=run.workflow_version_id,
                    event_type="model_usage",
                    model_name=e.model_name or None,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=in_tok + out_tok,
                    estimated_cost_usd=cost,
                    quantity=1,
                    metadata_json={
                        "charge_class": charge_class(meta.get("cost_source"), kind),
                        "cost_source": meta.get("cost_source"),
                        "usage_source": meta.get("usage_source"),
                        **({"provider_kind": kind} if kind else {}),
                    },
                )
            )
        elif e.event_type == "tool_completed":
            events.append(
                UsageEvent(
                    run_id=run.id,
                    workflow_id=run.workflow_id,
                    workflow_version_id=run.workflow_version_id,
                    event_type="tool_usage",
                    tool_name=e.tool_name or None,
                    quantity=1,
                    estimated_cost_usd=0.0,
                    metadata_json={},
                )
            )

    run_cost = (
        float(run.estimated_cost_usd)
        if run.estimated_cost_usd is not None
        else model_cost_total
    )
    in_total = int(run.total_input_tokens or 0)
    out_total = int(run.total_output_tokens or 0)
    events.append(
        UsageEvent(
            run_id=run.id,
            workflow_id=run.workflow_id,
            workflow_version_id=run.workflow_version_id,
            event_type="run_completed",
            input_tokens=in_total,
            output_tokens=out_total,
            total_tokens=in_total + out_total,
            estimated_cost_usd=run_cost,
            quantity=1,
            metadata_json={},
        )
    )
    return events


def build_usage_events(
    run: WorkflowRun, trace_events: list[Any], reused_checkpoints: list[Any] = ()
) -> list[UsageEvent]:
    """The complete usage set for a run, including earlier attempts.

    ``trace_events`` cover steps executed by *this* attempt; steps completed by
    an earlier attempt are reused from their checkpoints, whose rows carry the
    model, tokens and cost (audit A-TR-2: recovered runs used to lose those
    per-model rows).
    """
    events = _build_events(run, trace_events)
    extra: list[UsageEvent] = []
    for cp in reused_checkpoints:
        out = cp.output_json if isinstance(cp.output_json, dict) else {}
        if cp.node_type == "agent":
            in_tok, out_tok = int(cp.input_tokens or 0), int(cp.output_tokens or 0)
            extra.append(UsageEvent(
                run_id=run.id, workflow_id=run.workflow_id,
                workflow_version_id=run.workflow_version_id, event_type="model_usage",
                model_name=out.get("model") or None, input_tokens=in_tok, output_tokens=out_tok,
                total_tokens=in_tok + out_tok, estimated_cost_usd=float(cp.cost_usd or 0.0),
                quantity=1, metadata_json={"from_checkpoint": True},
            ))
        elif cp.node_type == "tool":
            extra.append(UsageEvent(
                run_id=run.id, workflow_id=run.workflow_id,
                workflow_version_id=run.workflow_version_id, event_type="tool_usage",
                tool_name=out.get("tool_name") or None, quantity=1, estimated_cost_usd=0.0,
                metadata_json={"from_checkpoint": True},
            ))
    # Keep the run_completed summary row last.
    return events[:-1] + extra + events[-1:]


def replace_run_usage(db: Session, events: list[UsageEvent]) -> None:
    """Write a run's usage set, replacing any earlier one (a resumed run is
    recorded again when it finishes; the new set is complete)."""
    if not events:
        return
    db.execute(delete(UsageEvent).where(UsageEvent.run_id == events[0].run_id))
    db.add_all(events)


def record_run_usage(db: Session, run: WorkflowRun, trace_events: list[Any]) -> int:
    """Idempotently record usage events for a run. Best-effort, never raises."""
    try:
        existing = db.scalar(
            select(func.count()).select_from(UsageEvent).where(UsageEvent.run_id == run.id)
        )
        if existing:
            return 0
        events = _build_events(run, trace_events)
        db.add_all(events)
        db.commit()
        return len(events)
    except Exception:  # noqa: BLE001 - usage recording must never break a run
        logger.warning("failed to record usage for run %s", run.id, exc_info=True)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0
