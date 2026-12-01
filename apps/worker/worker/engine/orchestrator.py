"""Orchestrates a single workflow run: validate, plan, execute, update status."""

import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.budget import BudgetLedger, BudgetLimits
from worker.engine.errors import (
    BudgetExceededError,
    EngineError,
    MaxRuntimeExceededError,
    MaxStepsExceededError,
    termination_reason_for,
)
from worker.engine.execution_planner import topological_order
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.input_node import InputNode
from worker.engine.nodes.output_node import OutputNode
from worker.engine.nodes.router_node import RouterNode
from worker.engine.nodes.tool_node import ToolNode
from worker.engine.trace_emitter import TraceEmitter
from worker.engine.workflow_loader import load_workflow_version
from worker.engine.workflow_validator import validate_graph
from worker.models import WorkflowRun
from worker.usage import record_run_usage

logger = logging.getLogger(__name__)

NODE_REGISTRY: dict[str, NodeExecutor] = {
    "input": InputNode(),
    "agent": AgentNode(),
    "tool": ToolNode(),
    "router": RouterNode(),
    "output": OutputNode(),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _predecessors(edges: list[dict[str, Any]]) -> dict[str, list[str]]:
    preds: dict[str, list[str]] = {}
    for edge in edges:
        preds.setdefault(edge["target"], []).append(edge["source"])
    return preds


def _node_input(
    node: dict[str, Any],
    preds: dict[str, list[str]],
    outputs: dict[str, Any],
    workflow_input: dict[str, Any],
) -> Any:
    if node["type"] == "input":
        return workflow_input
    sources = preds.get(node["id"], [])
    available = [outputs[s] for s in sources if s in outputs]
    if not available:
        return workflow_input
    if len(available) == 1:
        return available[0]
    return {s: outputs[s] for s in sources if s in outputs}


def execute_graph(
    graph: dict[str, Any], context: ExecutionContext, emitter: TraceEmitter
) -> Any:
    """Execute a validated graph in topological order; return final output."""
    nodes = graph["nodes"]
    edges = graph.get("edges") or []
    nodes_by_id = {n["id"]: n for n in nodes}

    order = topological_order(nodes, edges)
    preds = _predecessors(edges)

    for node_id in order:
        context.step_count += 1
        if context.step_count > context.max_steps:
            raise MaxStepsExceededError(
                f"Run exceeded max steps ({context.max_steps})."
            )
        if context.elapsed_seconds() > context.max_runtime_seconds:
            raise MaxRuntimeExceededError(
                f"Run exceeded max runtime ({context.max_runtime_seconds}s)."
            )
        # No headroom left at all: stop before starting another step.
        context.budget.ensure_available(node_id)

        node = nodes_by_id[node_id]
        node_input = _node_input(node, preds, context.node_outputs, context.input)
        executor = NODE_REGISTRY[node["type"]]

        emitter.emit_node_started(node_id)
        node_start = time.monotonic()
        try:
            output = executor.execute(node, context, node_input)
        except Exception as exc:
            latency_ms = int((time.monotonic() - node_start) * 1000)
            context.failed_node_id = node_id
            emitter.emit_node_failed(node_id, str(exc), latency_ms)
            raise
        latency_ms = int((time.monotonic() - node_start) * 1000)
        context.node_outputs[node_id] = output
        emitter.emit_node_completed(
            node_id,
            latency_ms,
            metadata={
                "output_type": output.get("type") if isinstance(output, dict) else type(output).__name__
            },
        )
        if context.on_node_completed is not None:
            context.on_node_completed(node_id)

    output_nodes = [n for n in nodes if n["type"] == "output"]
    if len(output_nodes) == 1:
        return context.node_outputs[output_nodes[0]["id"]]
    return {n["id"]: context.node_outputs[n["id"]] for n in output_nodes}


@dataclass(frozen=True)
class RunLimits:
    max_steps: int
    max_runtime_seconds: int
    max_cost_usd: float | None
    max_tokens: int | None


def _pick(key: str, *sources: dict[str, Any] | None) -> Any:
    for src in sources:
        if src and src.get(key) is not None:
            return src[key]
    return None


def resolve_limits(
    run_config: dict[str, Any] | None, stored: dict[str, Any] | None = None
) -> RunLimits:
    """Job config wins, then the run's stored config, then settings defaults.

    ``0`` is a real value (e.g. a zero-dollar budget), not "unset".
    """
    settings = get_settings()
    defaults = {
        "max_steps": settings.default_max_steps,
        "max_runtime_seconds": settings.default_max_runtime_seconds,
        "max_cost_usd": settings.default_max_cost_usd,
        "max_tokens": settings.default_max_tokens,
    }
    max_tokens = _pick("max_tokens", run_config, stored, defaults)
    max_cost = _pick("max_cost_usd", run_config, stored, defaults)
    return RunLimits(
        max_steps=int(_pick("max_steps", run_config, stored, defaults)),
        max_runtime_seconds=int(_pick("max_runtime_seconds", run_config, stored, defaults)),
        max_cost_usd=float(max_cost) if max_cost is not None else None,
        max_tokens=int(max_tokens) if max_tokens is not None else None,
    )


def _resolve_limits(run_config: dict[str, Any] | None) -> tuple[int, int, float]:
    """Backward-compatible tuple form (steps, runtime, cost)."""
    lim = resolve_limits(run_config)
    return lim.max_steps, lim.max_runtime_seconds, float(lim.max_cost_usd or 0.0)


def _model_totals(emitter: TraceEmitter) -> tuple[int, int]:
    tin = tout = 0
    for e in emitter.events:
        if e.event_type == "model_completed":
            tin += int(e.input_tokens or 0)
            tout += int(e.output_tokens or 0)
    return tin, tout


def _budget_record(ledger: BudgetLedger) -> dict[str, Any]:
    return ledger.snapshot().as_dict()


def execute_run(
    db: Session,
    run: WorkflowRun,
    run_config: dict[str, Any] | None = None,
    emitter: TraceEmitter | None = None,
) -> WorkflowRun:
    """Execute a queued run end to end, updating its status and output.

    When no ``emitter`` is supplied a sink-less one is used (events are recorded
    but not published/persisted) — production callers pass an emitter wired to
    Redis and ClickHouse.
    """
    if emitter is None:
        emitter = TraceEmitter.from_run(run)

    limits = resolve_limits(run_config, run.run_config_json)
    settings = get_settings()
    ledger = BudgetLedger(
        BudgetLimits(max_cost_usd=limits.max_cost_usd, max_tokens=limits.max_tokens),
        warn_ratio=settings.budget_warn_ratio,
        on_warning=lambda snap: emitter.emit_budget_warning(snap.as_dict()),
    )

    run.status = "running"
    run.started_at = _now()
    run.run_config_json = asdict(limits)
    run.budget_json = _budget_record(ledger)
    db.commit()
    emitter.emit_run_started()

    def on_node_completed(_node_id: str) -> None:
        # Live budget visibility for the API while the run is in flight.
        run.budget_json = _budget_record(ledger)
        run.estimated_cost_usd = ledger.snapshot().consumed_usd
        db.commit()

    start = time.monotonic()
    context: ExecutionContext | None = None
    try:
        version = load_workflow_version(db, run.workflow_version_id)
        graph = version.graph_json
        validate_graph(graph)

        context = ExecutionContext(
            run_id=str(run.id),
            workflow_id=str(run.workflow_id),
            workflow_version_id=str(run.workflow_version_id),
            input=run.input_json or {},
            run_config=run_config or {},
            max_steps=limits.max_steps,
            max_runtime_seconds=limits.max_runtime_seconds,
            max_cost_usd=float(limits.max_cost_usd or 0.0),
            emitter=emitter,
            db=db,
            budget=ledger,
            max_tokens=limits.max_tokens,
            on_node_completed=on_node_completed,
        )
        output = execute_graph(graph, context, emitter)

        _finalize_usage(run, ledger, emitter)
        run.status = "completed"
        run.termination_reason = "completed"
        run.output_json = output if isinstance(output, dict) else {"result": output}
        run.completed_at = _now()
        run.total_latency_ms = int((time.monotonic() - start) * 1000)
        db.commit()
        emitter.emit_run_completed(run.total_latency_ms)
        logger.info("run %s completed", run.id)
    except EngineError as exc:
        if isinstance(exc, BudgetExceededError):
            emitter.emit_budget_exceeded(
                node_id=exc.node_id,
                kind=exc.kind,
                requested=float(exc.requested),
                available=float(exc.available),
                limit=float(exc.limit),
                snapshot=_budget_record(ledger),
            )
        _finalize_usage(run, ledger, emitter)
        latency_ms = _mark_failed(db, run, str(exc), start, termination_reason_for(exc))
        emitter.emit_run_failed(str(exc), latency_ms)
        logger.warning("run %s failed: %s", run.id, exc)
    except Exception as exc:  # noqa: BLE001 - never let the worker crash on a job
        reason = (
            "node_failed" if context is not None and context.failed_node_id else "error"
        )
        _finalize_usage(run, ledger, emitter)
        latency_ms = _mark_failed(db, run, f"Unexpected error: {exc}", start, reason)
        emitter.emit_run_failed(f"Unexpected error: {exc}", latency_ms)
        logger.exception("run %s failed unexpectedly", run.id)

    # Record usage from the in-memory trace events (idempotent, best-effort).
    record_run_usage(db, run, emitter.events)

    return run


def _finalize_usage(run: WorkflowRun, ledger: BudgetLedger, emitter: TraceEmitter) -> None:
    # Charge anything still in flight (timed-out calls) before persisting totals.
    ledger.settle_outstanding()
    snap = ledger.snapshot()
    tin, tout = _model_totals(emitter)
    run.total_input_tokens = tin
    run.total_output_tokens = tout
    run.estimated_cost_usd = snap.consumed_usd
    run.budget_json = snap.as_dict()


def _mark_failed(
    db: Session,
    run: WorkflowRun,
    message: str,
    start: float,
    termination_reason: str = "error",
) -> int:
    latency_ms = int((time.monotonic() - start) * 1000)
    run.status = "failed"
    run.error_message = message
    run.termination_reason = termination_reason
    run.completed_at = _now()
    run.total_latency_ms = latency_ms
    db.commit()
    return latency_ms
