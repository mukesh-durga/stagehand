"""Usage tracking: record per-run usage events, summarize, and backfill."""

import uuid
from typing import Any

from sqlalchemy import case, func, select, true
from sqlalchemy.orm import Session

from app.db.models.run import WorkflowRun
from app.db.models.usage import UsageEvent
from app.db.trace_store import TraceStore
from app.schemas.usage import UsageEventResponse, UsageSummaryResponse
from app.services.diff_service import _rows_to_dicts


# Who (if anyone) charges for a model call. The usage page keeps these apart:
# local inference is free, simulated costs are not money, and estimated
# provider charges are Stagehand's estimate of what *your* provider will bill.
CHARGE_CLASSES = {
    "local_free": "Local inference (no per-call charge)",
    "simulated": "Simulated cost (mock provider, not money)",
    "your_provider": "Your provider key (estimated; the provider bills you)",
    "platform_provider": "Platform provider key (estimated)",
    "unknown": "Price unknown",
}


def _meta(e: dict[str, Any]) -> dict[str, Any]:
    m = e.get("metadata_json")
    if isinstance(m, str):
        import json

        try:
            m = json.loads(m) if m else {}
        except ValueError:
            m = {}
    return m if isinstance(m, dict) else {}


def charge_class(cost_source: str | None, provider_kind: str | None) -> str:
    """Classify one model call from its trace metadata (``cost_source`` from
    worker.ai.pricing; ``provider_kind`` is set only on BYOK calls)."""
    if cost_source == "simulated":
        return "simulated"
    if cost_source == "local_compute" or provider_kind == "byok_local":
        return "local_free"
    if provider_kind:
        return "your_provider"
    if cost_source == "price_table":
        return "platform_provider"
    return "unknown"


def _build_usage_events(
    run: WorkflowRun, trace_events: list[dict[str, Any]]
) -> list[UsageEvent]:
    """Build (not persist) usage events for a run from its trace events."""
    events: list[UsageEvent] = []
    model_cost_total = 0.0
    called: dict[str, dict[str, Any]] = {}  # node -> metadata of its latest model_called

    for e in trace_events:
        if e.get("event_type") == "model_called":
            called[str(e.get("node_id") or "")] = _meta(e)
        if e.get("event_type") == "model_completed":
            meta = _meta(e)
            kind = called.get(str(e.get("node_id") or ""), {}).get("provider_kind")
            in_tok = int(e.get("input_tokens") or 0)
            out_tok = int(e.get("output_tokens") or 0)
            cost = float(e.get("estimated_cost_usd") or 0.0)
            model_cost_total += cost
            events.append(
                UsageEvent(
                    run_id=run.id,
                    workflow_id=run.workflow_id,
                    workflow_version_id=run.workflow_version_id,
                    event_type="model_usage",
                    model_name=e.get("model_name") or None,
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
        elif e.get("event_type") == "tool_completed":
            events.append(
                UsageEvent(
                    run_id=run.id,
                    workflow_id=run.workflow_id,
                    workflow_version_id=run.workflow_version_id,
                    event_type="tool_usage",
                    tool_name=e.get("tool_name") or None,
                    quantity=1,
                    estimated_cost_usd=0.0,
                )
            )

    run_cost = (
        float(run.estimated_cost_usd)
        if run.estimated_cost_usd is not None
        else model_cost_total
    )
    events.append(
        UsageEvent(
            run_id=run.id,
            workflow_id=run.workflow_id,
            workflow_version_id=run.workflow_version_id,
            event_type="run_completed",
            input_tokens=int(run.total_input_tokens or 0),
            output_tokens=int(run.total_output_tokens or 0),
            total_tokens=int((run.total_input_tokens or 0) + (run.total_output_tokens or 0)),
            estimated_cost_usd=run_cost,
            quantity=1,
        )
    )
    return events


def record_run_usage(
    db: Session, run: WorkflowRun, trace_events: list[dict[str, Any]]
) -> int:
    """Idempotently record usage events for a run. Returns rows inserted."""
    existing = db.scalar(
        select(func.count()).select_from(UsageEvent).where(UsageEvent.run_id == run.id)
    )
    if existing:
        return 0
    events = _build_usage_events(run, trace_events)
    db.add_all(events)
    db.commit()
    return len(events)


def backfill(db: Session, store: TraceStore, workflow_ids: Any = None) -> int:
    """Record usage for completed/failed runs that have none yet (owner-scoped)."""
    store.ensure_ready()
    stmt = select(WorkflowRun).where(WorkflowRun.status.in_(("completed", "failed")))
    if workflow_ids is not None:
        stmt = stmt.where(WorkflowRun.workflow_id.in_(workflow_ids))
    runs = db.scalars(stmt).all()
    total = 0
    for run in runs:
        existing = db.scalar(
            select(func.count()).select_from(UsageEvent).where(UsageEvent.run_id == run.id)
        )
        if existing:
            continue
        trace_events = _rows_to_dicts(store.get_events_by_run_id(run.id))
        total += record_run_usage(db, run, trace_events)
    return total


def _to_response(row: UsageEvent) -> UsageEventResponse:
    return UsageEventResponse.model_validate(row, from_attributes=True)


def list_usage_events(
    db: Session,
    *,
    run_id: uuid.UUID | None = None,
    workflow_id: uuid.UUID | None = None,
    event_type: str | None = None,
    limit: int = 100,
    workflow_ids: Any = None,
) -> list[UsageEventResponse]:
    stmt = select(UsageEvent)
    if workflow_ids is not None:
        stmt = stmt.where(UsageEvent.workflow_id.in_(workflow_ids))
    if run_id is not None:
        stmt = stmt.where(UsageEvent.run_id == run_id)
    if workflow_id is not None:
        stmt = stmt.where(UsageEvent.workflow_id == workflow_id)
    if event_type is not None:
        stmt = stmt.where(UsageEvent.event_type == event_type)
    stmt = stmt.order_by(UsageEvent.created_at.desc()).limit(limit)
    return [_to_response(r) for r in db.scalars(stmt)]


def get_usage_summary(db: Session, workflow_ids: Any = None) -> UsageSummaryResponse:
    # Owner scope applied to every aggregate below.
    scope = UsageEvent.workflow_id.in_(workflow_ids) if workflow_ids is not None else true()

    def count(event_type: str) -> int:
        return db.scalar(
            select(func.count())
            .select_from(UsageEvent)
            .where(UsageEvent.event_type == event_type, scope)
        ) or 0

    total_runs = count("run_completed")
    total_model_calls = count("model_usage")
    total_tool_calls = count("tool_usage")

    # Tokens are summed over model_usage events.
    in_tok, out_tok, tok = db.execute(
        select(
            func.coalesce(func.sum(UsageEvent.input_tokens), 0),
            func.coalesce(func.sum(UsageEvent.output_tokens), 0),
            func.coalesce(func.sum(UsageEvent.total_tokens), 0),
        ).where(UsageEvent.event_type == "model_usage", scope)
    ).one()

    # Total cost summed over run_completed events (avoids double-counting models).
    total_cost = db.scalar(
        select(func.coalesce(func.sum(UsageEvent.estimated_cost_usd), 0.0)).where(
            UsageEvent.event_type == "run_completed", scope
        )
    ) or 0.0

    cost_by_model = {
        (m or "unknown"): round(float(c), 6)
        for m, c in db.execute(
            select(UsageEvent.model_name, func.sum(UsageEvent.estimated_cost_usd))
            .where(UsageEvent.event_type == "model_usage", scope)
            .group_by(UsageEvent.model_name)
        ).all()
    }

    cost_by_workflow = {
        str(w): round(float(c), 6)
        for w, c in db.execute(
            select(UsageEvent.workflow_id, func.sum(UsageEvent.estimated_cost_usd))
            .where(UsageEvent.event_type == "run_completed", scope)
            .group_by(UsageEvent.workflow_id)
        ).all()
        if w is not None
    }

    usage_by_day = {
        d.strftime("%Y-%m-%d"): int(n)
        for d, n in db.execute(
            select(func.date(UsageEvent.created_at), func.count())
            .where(UsageEvent.event_type == "run_completed", scope)
            .group_by(func.date(UsageEvent.created_at))
            .order_by(func.date(UsageEvent.created_at))
        ).all()
    }

    cls = UsageEvent.metadata_json["charge_class"].astext
    reported = UsageEvent.metadata_json["usage_source"].astext == "provider_reported"
    by_charge_class = {
        (c or "unclassified"): {
            "label": CHARGE_CLASSES.get(c or "", "Recorded before charge classes existed"),
            "calls": int(n), "tokens": int(t or 0), "estimated_cost_usd": round(float(cost or 0.0), 6),
            "provider_reported_calls": int(rep or 0),
        }
        for c, n, t, cost, rep in db.execute(
            select(cls, func.count(), func.sum(UsageEvent.total_tokens), func.sum(UsageEvent.estimated_cost_usd),
                   func.sum(case((reported, 1), else_=0)))
            .where(UsageEvent.event_type == "model_usage", scope)
            .group_by(cls)
        ).all()
    }

    return UsageSummaryResponse(
        by_charge_class=by_charge_class,
        total_runs=total_runs,
        total_model_calls=total_model_calls,
        total_tool_calls=total_tool_calls,
        total_input_tokens=int(in_tok),
        total_output_tokens=int(out_tok),
        total_tokens=int(tok),
        total_estimated_cost_usd=round(float(total_cost), 6),
        cost_by_model=cost_by_model,
        cost_by_workflow=cost_by_workflow,
        usage_by_day=usage_by_day,
    )
