"""Orchestrates a single workflow run: lease, load, validate, execute, checkpoint.

Durable execution (runtime upgrade phase 2)
-------------------------------------------
A run executes only under a lease (``engine.run_store``). Each step is
checkpointed in ``node_executions``: a step's completed output is persisted
before the next dependent step starts, so a worker that takes over a crashed
run reuses completed steps instead of re-executing them. Every write is fenced
by the lease's fencing token, so a worker that lost ownership cannot overwrite
the new owner's results.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from worker import faults
from worker.config import get_settings
from worker.engine.budget import BudgetLedger, BudgetLimits
from worker.engine.context import ExecutionContext
from worker.engine.errors import (
    BudgetExceededError,
    EngineError,
    MaxRuntimeExceededError,
    MaxStepsExceededError,
    ReconciliationRequiredError,
    RunCancelledError,
    termination_reason_for,
)
from worker.engine.execution_planner import topological_order
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.nodes.base import NodeExecutor
from worker.engine.nodes.document_node import DocumentNode
from worker.engine.nodes.input_node import InputNode
from worker.engine.nodes.output_node import OutputNode
from worker.engine.nodes.retrieve_node import RetrieveNode
from worker.engine.nodes.router_node import RouterNode
from worker.engine.nodes.tool_node import ToolNode
from worker.engine.nodes.transcribe_node import TranscribeNode
from worker.engine.nodes.vision_node import VisionNode
from worker.engine.retry_manager import RetryBudget
from worker.engine.run_state import CANCELLED, COMPLETED, FAILED, NEEDS_RECONCILIATION
from worker.engine.run_store import CancelRequestedError, Lease, LeaseLostError, RunStore
from worker.engine.trace_emitter import TraceEmitter
from worker.engine.workflow_loader import load_workflow_version
from worker.engine.workflow_validator import validate_graph
from worker.models import User, Workflow, WorkflowRun
from worker.usage import build_usage_events, record_run_usage

logger = logging.getLogger(__name__)

NODE_REGISTRY: dict[str, NodeExecutor] = {
    "input": InputNode(),
    "agent": AgentNode(),
    "tool": ToolNode(),
    "router": RouterNode(),
    "output": OutputNode(),
    "vision": VisionNode(),
    "document": DocumentNode(),
    "transcribe": TranscribeNode(),
    "retrieve": RetrieveNode(),
}


class WorkerShutdown(Exception):
    """Graceful shutdown requested; hand the run to another worker."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _predecessors(edges: list[dict[str, Any]]) -> dict[str, list[str]]:
    preds: dict[str, list[str]] = {}
    for edge in edges:
        preds.setdefault(edge["target"], []).append(edge["source"])
    return preds


def _check_ownership(context: ExecutionContext) -> None:
    if context.lease is not None and context.lease.lost.is_set():
        raise LeaseLostError(f"lease on run {context.run_id} lost")
    if context.stop_event is not None and context.stop_event.is_set():
        raise WorkerShutdown("worker shutting down")


# Deterministic, side-effect-free, zero-cost steps: never checkpointed.
_UNCHECKPOINTED = frozenset({"input", "output"})

# Scheduler wake-up interval while nodes run (cancel / lease-loss detection).
_POLL_S = 1.0

# Process-wide cap on concurrently executing node threads (across all runs).
_NODE_SLOTS = threading.BoundedSemaphore(max(1, get_settings().worker_max_concurrent_nodes))


def _run_node(
    executor: NodeExecutor, node: dict[str, Any], context: ExecutionContext, node_input: Any
) -> Any:
    """Body of one node thread."""
    with _NODE_SLOTS:
        if context.cancel_event.is_set():
            raise RunCancelledError("run cancelled before node start")
        faults.hit("before_node_execute")
        return executor.execute(node, context, node_input)


def _check_cancel_requested(context: ExecutionContext) -> None:
    """Step-boundary cancellation check.

    Every fenced transaction reads the cancel flag under the run's row lock
    (Phase 21). When one ran since the last check (typically the step that
    just finished), its observation is used instead of another SELECT. A
    checkpointed step also re-checks atomically when it starts
    (``RunStore.node_started``), so no step starts once cancellation is
    recorded. Only the periodic wake-ups while steps run (no fenced write in
    between) read the flag here.
    """
    store: RunStore | None = context.store
    lease: Lease | None = context.lease
    if lease is not None:
        if lease.cancel_seen.is_set():
            raise RunCancelledError("cancelled by user")
        if lease.fenced_since_check:
            lease.fenced_since_check = False
            return
    if store is not None and store.cancel_requested(context.run.id):
        raise RunCancelledError("cancelled by user")


def execute_graph(
    graph: dict[str, Any], context: ExecutionContext, emitter: TraceEmitter
) -> Any:
    """Dependency-aware parallel execution of a validated DAG.

    * A node becomes *ready* when all its predecessors completed; ready nodes
      are started in declaration order (deterministic), at most
      ``context.max_concurrency`` at a time, on a bounded thread pool.
    * Checkpoints, step limits, budget checks and output bookkeeping happen on
      this (scheduler) thread; node threads only execute.
    * Fail-fast: the first failure (or a cancellation / deadline) stops new
      starts and signals ``cancel_event``; in-flight siblings finish or stop at
      their next check and are checkpointed, then the first failure is raised.
    """
    nodes = graph["nodes"]
    edges = graph.get("edges") or []
    nodes_by_id = {n["id"]: n for n in nodes}
    topological_order(nodes, edges)  # raises on cycles
    index = {n["id"]: i for i, n in enumerate(nodes)}
    preds = _predecessors(edges)
    # Edges keyed with their sourceHandle: a router activates only the edges of
    # its selected branches; everything reachable only through inactive edges
    # is skipped (and checkpointed as skipped).
    in_edges: dict[str, list[tuple[str, str | None]]] = {nid: [] for nid in nodes_by_id}
    out_edges: dict[str, list[tuple[str, str | None]]] = {nid: [] for nid in nodes_by_id}
    for e in edges:
        handle = e.get("sourceHandle")
        in_edges[e["target"]].append((e["source"], handle))
        out_edges[e["source"]].append((e["target"], handle))
    edge_active: dict[tuple[str, str, str | None], bool] = {}
    remaining = {nid: {s for s, _ in in_edges[nid]} for nid in nodes_by_id}
    ready = sorted((nid for nid, deps in remaining.items() if not deps), key=index.__getitem__)
    started: set[str] = set()
    skipped: set[str] = set()

    store: RunStore | None = context.store
    lease: Lease | None = context.lease
    concurrency = max(1, int(context.max_concurrency))
    pool = ThreadPoolExecutor(
        max_workers=concurrency, thread_name_prefix=f"run-{context.run_id[:8]}"
    )
    running: dict[Future, tuple[str, Any, float]] = {}
    failure: BaseException | None = None

    def active_input(node: dict[str, Any]) -> Any:
        if node["type"] == "input":
            return context.input
        values = {}
        for src, handle in in_edges[node["id"]]:
            if edge_active.get((src, node["id"], handle)):
                out = context.node_outputs.get(src)
                # Routers are transparent: downstream nodes see the router's input.
                if nodes_by_id[src]["type"] == "router" and isinstance(out, dict):
                    out = out.get("input")
                values.setdefault(src, out)
        if not values:
            return context.input
        if len(values) == 1:
            return next(iter(values.values()))
        return values

    def mark_done(node_id: str, output: Any = None, was_skipped: bool = False) -> None:
        selected = None
        if not was_skipped and nodes_by_id[node_id]["type"] == "router" and isinstance(output, dict):
            selected = output.get("selected")  # None = pass-through router
        for nxt, handle in out_edges[node_id]:
            active = (not was_skipped) and (selected is None or handle in selected)
            edge_active[(node_id, nxt, handle)] = active
        for nxt in dict.fromkeys(t for t, _ in out_edges[node_id]):
            remaining[nxt].discard(node_id)
            if remaining[nxt] or nxt in started or nxt in ready:
                continue
            if any(edge_active.get((s, nxt, h)) for s, h in in_edges[nxt]):
                ready.append(nxt)
                ready.sort(key=index.__getitem__)
            else:
                skip(nxt)

    def skip(node_id: str) -> None:
        """No active incoming edge: the node is not on the selected path."""
        started.add(node_id)
        skipped.add(node_id)
        emitter.emit_node_skipped(node_id, reason="not on a selected branch")
        if store is not None and lease is not None:
            store.node_skipped(
                lease, run=context.run, node_id=node_id,
                node_type=nodes_by_id[node_id]["type"], depends_on=preds.get(node_id, []),
            )
        mark_done(node_id, was_skipped=True)

    def fail(exc: BaseException) -> None:
        nonlocal failure
        if failure is None:
            failure = exc
        context.cancel_event.set()

    try:
        while ready or running:
            if failure is None:
                try:
                    _check_ownership(context)
                    _check_cancel_requested(context)
                    if context.elapsed_seconds() > context.max_runtime_seconds:
                        raise MaxRuntimeExceededError(
                            f"Run exceeded max runtime ({context.max_runtime_seconds}s)."
                        )
                except (LeaseLostError, WorkerShutdown, EngineError) as exc:
                    fail(exc)

            # Start as many ready nodes as the concurrency limit allows.
            while failure is None and ready and len(running) < concurrency:
                node_id = ready.pop(0)
                started.add(node_id)
                node = nodes_by_id[node_id]
                checkpoint = context.checkpoints.get(node_id)
                if checkpoint is not None and checkpoint.status == COMPLETED:
                    # Completed in an earlier attempt: reuse, never re-execute.
                    context.step_count += 1
                    context.node_outputs[node_id] = checkpoint.output_json
                    context.reused_nodes.append(node_id)
                    emitter.emit_checkpoint_reused(
                        node_id,
                        attempt=checkpoint.attempt_count,
                        worker_id=checkpoint.worker_id or "",
                    )
                    # A reused router checkpoint replays its recorded decision.
                    mark_done(node_id, checkpoint.output_json)
                    continue
                context.step_count += 1
                try:
                    if context.step_count > context.max_steps:
                        raise MaxStepsExceededError(
                            f"Run exceeded max steps ({context.max_steps})."
                        )
                    # No headroom left at all: don't start another step.
                    context.budget.ensure_available(node_id)
                except EngineError as exc:
                    fail(exc)
                    break
                node_input = active_input(node)
                row = None
                # Pure, free steps (input/output) are recomputed on recovery
                # instead of checkpointed: saves two fenced commits each.
                if store is not None and lease is not None and node["type"] not in _UNCHECKPOINTED:
                    try:
                        row = store.node_started(
                            lease,
                            run=context.run,
                            node_id=node_id,
                            node_type=node["type"],
                            node_input=node_input,
                            depends_on=preds.get(node_id, []),
                        )
                    except CancelRequestedError:
                        fail(RunCancelledError("cancelled by user"))
                        break
                emitter.emit_node_started(node_id)
                fut = pool.submit(_run_node, NODE_REGISTRY[node["type"]], node, context, node_input)
                running[fut] = (node_id, row, time.monotonic())

            if not running:
                if failure is not None:
                    break
                continue  # reused checkpoints may have made more nodes ready

            # Wait for the next completion, bounded by the run deadline. After a
            # failure, in-flight siblings get a short grace period to finish and
            # be checkpointed, never beyond the deadline.
            budget_s = context.max_runtime_seconds - context.elapsed_seconds()
            if isinstance(failure, MaxRuntimeExceededError):
                break  # deadline passed: abandon in-flight work now
            # Wake at least every _POLL_S while nodes run, so cancellation and
            # lease loss are noticed mid-step, not after it (audit A-DX-4).
            timeout = (max(0.05, min(_POLL_S, budget_s)) if failure is None
                       else max(0.05, min(5.0, budget_s)))
            done, _ = wait(running, timeout=timeout, return_when=FIRST_COMPLETED)
            if not done:
                if failure is None and budget_s > _POLL_S:
                    continue  # periodic check only; the deadline has not passed
                if failure is None:
                    fail(MaxRuntimeExceededError(
                        f"Run exceeded max runtime ({context.max_runtime_seconds}s)."
                    ))
                    continue
                break  # in-flight nodes did not stop in time: abandon them

            for fut in sorted(done, key=lambda f: index[running[f][0]]):
                node_id, row, t0 = running.pop(fut)
                latency_ms = int((time.monotonic() - t0) * 1000)
                exc = fut.exception()
                if exc is not None and not isinstance(exc, Exception):
                    raise exc  # simulated/real process death: no bookkeeping
                if exc is None:
                    output = fut.result()
                    faults.hit("after_node_execute")  # result in memory only
                    if row is not None:
                        store.node_finished(
                            lease, row, status=COMPLETED, output=output,
                            latency_ms=latency_ms, usage=context.node_usage.get(node_id),
                            run=context.run, ledger=context.budget,
                        )
                    faults.hit("after_checkpoint")
                    context.node_outputs[node_id] = output
                    emitter.emit_node_completed(
                        node_id,
                        latency_ms,
                        metadata={
                            "node_type": nodes_by_id[node_id]["type"],
                            "output_type": output.get("type")
                            if isinstance(output, dict)
                            else type(output).__name__,
                        },
                    )
                    if context.on_node_completed is not None:
                        context.on_node_completed(node_id)
                    mark_done(node_id, output)
                    continue

                cancelled = isinstance(exc, RunCancelledError) and failure is not None
                if not cancelled:
                    context.failed_node_id = context.failed_node_id or node_id
                emitter.emit_node_failed(
                    node_id, str(exc), latency_ms, metadata={"node_type": nodes_by_id[node_id]["type"]}
                )
                if row is not None and not isinstance(exc, LeaseLostError):
                    status = (
                        NEEDS_RECONCILIATION
                        if isinstance(exc, ReconciliationRequiredError)
                        else CANCELLED if isinstance(exc, RunCancelledError) else FAILED
                    )
                    try:
                        store.node_finished(
                            lease, row, status=status, error=str(exc),
                            latency_ms=latency_ms, usage=context.node_usage.get(node_id),
                        )
                    except LeaseLostError as lost:
                        fail(lost)
                fail(exc)

        if failure is not None:
            raise failure
    except BaseException:
        # Leaving with work possibly in flight (failure, crash, lease loss):
        # in-flight siblings stop at their next model/tool call (A-DX-8).
        context.cancel_event.set()
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    output_nodes = [n for n in nodes if n["type"] == "output" and n["id"] not in skipped]
    if len(output_nodes) == 1:
        return context.node_outputs[output_nodes[0]["id"]]
    if not output_nodes:
        return {"skipped_outputs": sorted(n["id"] for n in nodes if n["type"] == "output")}
    return {n["id"]: context.node_outputs[n["id"]] for n in output_nodes}


@dataclass(frozen=True)
class RunLimits:
    max_steps: int
    max_runtime_seconds: int
    max_cost_usd: float | None
    max_tokens: int | None
    max_concurrency: int = 1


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
        "max_concurrency": settings.default_run_concurrency,
    }
    max_tokens = _pick("max_tokens", run_config, stored, defaults)
    max_cost = _pick("max_cost_usd", run_config, stored, defaults)
    return RunLimits(
        max_steps=int(_pick("max_steps", run_config, stored, defaults)),
        max_runtime_seconds=int(_pick("max_runtime_seconds", run_config, stored, defaults)),
        max_cost_usd=float(max_cost) if max_cost is not None else None,
        max_tokens=int(max_tokens) if max_tokens is not None else None,
        max_concurrency=max(1, min(16, int(_pick("max_concurrency", run_config, stored, defaults)))),
    )


def _resolve_limits(run_config: dict[str, Any] | None) -> tuple[int, int, float]:
    """Backward-compatible tuple form (steps, runtime, cost)."""
    lim = resolve_limits(run_config)
    return lim.max_steps, lim.max_runtime_seconds, float(lim.max_cost_usd or 0.0)


@dataclass
class RunOutcome:
    """What happened to a run handed to ``execute_run_under_lease``."""

    run: WorkflowRun
    kind: str  # finished | not_acquired | lease_lost | handoff


def _ledger_for(run: WorkflowRun, limits: RunLimits, lease: Lease) -> BudgetLedger:
    """Rebuild the ledger; on recovery, in-flight reservations count as spent."""
    snap = run.budget_json or {}
    consumed = float(snap.get("consumed_usd") or 0.0)
    consumed_tokens = int(snap.get("consumed_tokens") or 0)
    if lease.is_recovery:
        consumed += float(snap.get("reserved_usd") or 0.0)
        consumed_tokens += int(snap.get("reserved_tokens") or 0)
    return BudgetLedger(
        BudgetLimits(max_cost_usd=limits.max_cost_usd, max_tokens=limits.max_tokens),
        consumed_usd=consumed,
        consumed_tokens=consumed_tokens,
        warn_ratio=get_settings().budget_warn_ratio,
    )


def execute_run_under_lease(
    db: Session,
    run: WorkflowRun,
    run_config: dict[str, Any] | None = None,
    emitter: TraceEmitter | None = None,
    *,
    lease: Lease | None = None,
    store: RunStore | None = None,
    worker_id: str | None = None,
    stop_event: threading.Event | None = None,
) -> RunOutcome:
    store = store or RunStore(db)
    settings = get_settings()
    if lease is None:
        lease = store.acquire(run.id, worker_id or default_worker_id(), settings.lease_ttl_seconds)
        if lease is None:
            db.refresh(run)
            return RunOutcome(run, "not_acquired")
    db.refresh(run)
    faults.hit("after_acquire")
    try:
        return _run_owned(db, run, run_config, emitter, lease, store, stop_event)
    except SQLAlchemyError as exc:
        # The run store is unavailable or a write's outcome is unknown (e.g. the
        # COMMIT landed but its response was lost). Neither fail the run nor
        # crash the worker (audit A-DX-1): roll back, give the lease up if the
        # DB answers, and leave the message pending. Recovery resumes from the
        # checkpoints that did commit; deterministic errors end in dead-letter
        # after max attempts.
        logger.warning("run %s: run store unavailable (%s); leaving for redelivery",
                       run.id, type(exc).__name__)
        store._rollback()
        try:
            store.release_for_handoff(lease)
        except Exception:  # noqa: BLE001 - lease expires on its own
            pass
        return RunOutcome(run, "store_unavailable")


def _is_connectivity(exc: BaseException) -> bool:
    return isinstance(exc, (OperationalError, InterfaceError)) or (
        isinstance(exc, DBAPIError) and bool(exc.connection_invalidated)
    )


def _run_owned(
    db: Session,
    run: WorkflowRun,
    run_config: dict[str, Any] | None,
    emitter: TraceEmitter | None,
    lease: Lease,
    store: RunStore,
    stop_event: threading.Event | None,
) -> RunOutcome:
    settings = get_settings()

    if emitter is None:
        emitter = TraceEmitter.from_run(run)
    emitter.lease = lease

    limits = resolve_limits(run_config, run.run_config_json)
    ledger = _ledger_for(run, limits, lease)

    def persist_budget(snap: Any, kind: str) -> None:
        # Reservations are persisted (fenced) BEFORE the provider call starts, so
        # after a crash the next owner charges in-flight spend. Settlements are
        # not written separately: the next checkpoint write carries the latest
        # snapshot (store.node_finished(budget=...)), and until then the persisted
        # reservation over-states spend, never under-states it. Saves one fenced
        # write per model call (measured in docs/performance.md).
        if kind == "reserve":
            store.save_budget(lease, run, ledger)  # snapshot read under the lock

    ledger._on_warning = lambda snap: emitter.emit_budget_warning(snap.as_dict())
    ledger._on_change = persist_budget

    checkpoints = store.load_checkpoints(run.id) if lease.is_recovery else {}
    store.update_run(lease, run, run_config_json=asdict(limits), budget_json=ledger.snapshot().as_dict())

    if lease.is_recovery:
        emitter.emit_run_recovered(
            attempt=lease.attempt,
            fencing_token=lease.fencing_token,
            worker_id=lease.worker_id,
            completed_checkpoints=sorted(
                k for k, v in checkpoints.items() if v.status == COMPLETED
            ),
        )
    else:
        emitter.emit_run_started()

    started_at = run.started_at or _now()
    context: ExecutionContext | None = None
    try:
        version = load_workflow_version(db, run.workflow_version_id)
        graph = version.graph_json
        validate_graph(graph)
        owner = store.use(lambda s: s.scalar(select(Workflow.owner_id).where(Workflow.id == run.workflow_id)))
        role = store.use(lambda s: s.scalar(select(User.role).where(User.id == owner))) if owner else None
        from worker.quotas import RunQuota

        quota = RunQuota.for_owner(owner, role, run.id)
        ledger.quota = quota  # metered_generate reserves model calls against it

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
            store=store,
            lease=lease,
            run=run,
            checkpoints=checkpoints,
            stop_event=stop_event,
            cancel_event=lease.halt,
            max_concurrency=limits.max_concurrency,
            retry_budget=RetryBudget(settings.max_retries_per_run),
            owner_id=str(owner) if owner else None,
            quota=quota,
        )
        output = execute_graph(graph, context, emitter)
        faults.hit("before_complete")

        totals = _totals(ledger, context, checkpoints)
        latency_ms = _elapsed_ms(started_at)
        store.finish(
            lease,
            run,
            COMPLETED,
            in_same_tx=_usage_writer(run, emitter, context, checkpoints),
            termination_reason="completed",
            output_json=output if isinstance(output, dict) else {"result": output},
            completed_at=_now(),
            total_latency_ms=latency_ms,
            **totals,
        )
        faults.hit("after_terminal_commit")
        emitter.emit_run_completed(latency_ms)
        logger.info("run %s completed (attempt %s)", run.id, lease.attempt)
    except LeaseLostError:
        logger.warning("run %s: lease lost; stopping without writing", run.id)
        return RunOutcome(run, "lease_lost")
    except WorkerShutdown:
        store.release_for_handoff(lease)
        logger.info("run %s: released for handoff (graceful shutdown)", run.id)
        return RunOutcome(run, "handoff")
    except RunCancelledError as exc:
        latency_ms = _elapsed_ms(started_at)
        try:
            store.finish(
                lease,
                run,
                CANCELLED,
                in_same_tx=_usage_writer(run, emitter, context, checkpoints),
                error_message=str(exc),
                termination_reason="cancelled",
                completed_at=_now(),
                total_latency_ms=latency_ms,
                **_totals(ledger, context, checkpoints),
            )
        except LeaseLostError:
            return RunOutcome(run, "lease_lost")
        emitter.emit_run_cancelled(f"cancelled: {exc}", latency_ms)
        logger.info("run %s cancelled", run.id)
    except ReconciliationRequiredError as exc:
        # Pause, don't fail: a human resolves the receipt, then resumes the run.
        latency_ms = _elapsed_ms(started_at)
        try:
            store.finish(
                lease,
                run,
                NEEDS_RECONCILIATION,
                in_same_tx=_usage_writer(run, emitter, context, checkpoints),
                error_message=str(exc),
                termination_reason="needs_reconciliation",
                total_latency_ms=latency_ms,
                **_totals(ledger, context, checkpoints),
            )
        except LeaseLostError:
            return RunOutcome(run, "lease_lost")
        emitter.emit_run_needs_reconciliation(str(exc), latency_ms)
        logger.warning("run %s needs reconciliation: %s", run.id, exc)
    except SQLAlchemyError as exc:
        if _is_connectivity(exc):
            raise  # outcome unknown: handled by execute_run_under_lease
        # Deterministic DB error (data rejected, constraint): the session was
        # rolled back by the store; fail the run cleanly (audit A-DX-1).
        store._rollback()
        if not _fail(store, lease, run, ledger, context, checkpoints,
                     f"Database error: {type(getattr(exc, 'orig', None) or exc).__name__}: "
                     f"{getattr(exc, 'orig', None) or exc}"[:1000],
                     "error", started_at, emitter):
            return RunOutcome(run, "lease_lost")
        logger.warning("run %s failed on a database error: %s", run.id, type(exc).__name__)
    except EngineError as exc:
        if isinstance(exc, BudgetExceededError):
            emitter.emit_budget_exceeded(
                node_id=exc.node_id,
                kind=exc.kind,
                requested=float(exc.requested),
                available=float(exc.available),
                limit=float(exc.limit),
                snapshot=ledger.snapshot().as_dict(),
            )
        if not _fail(store, lease, run, ledger, context, checkpoints, str(exc),
                     termination_reason_for(exc), started_at, emitter):
            return RunOutcome(run, "lease_lost")
        logger.warning("run %s failed: %s", run.id, exc)
    except Exception as exc:  # noqa: BLE001 - never let the worker crash on a job
        failed_node = context.failed_node_id if context is not None else None
        # A node that failed after its retries and fallback (provider error,
        # configured timeout) is an expected outcome: name the node. Anything
        # else is a bug and keeps the stack trace.
        reason = "node_failed" if failed_node else "error"
        if type(exc).__name__ == "QuotaExceededError":
            reason = "quota_exceeded"  # a daily quota, with its reset time in the message
        message = f"Node '{failed_node}' failed: {exc}" if failed_node else f"Unexpected error: {exc}"
        if not _fail(store, lease, run, ledger, context, checkpoints, message, reason, started_at, emitter):
            return RunOutcome(run, "lease_lost")
        if failed_node:
            logger.warning("run %s failed at node %s: %s", run.id, failed_node, exc)
        else:
            logger.exception("run %s failed unexpectedly", run.id)

    # Usage is written in the terminal transaction (_usage_writer). This
    # idempotent fallback only matters if that savepoint failed.
    with store.lock:
        record_run_usage(db, run, emitter.events)
    return RunOutcome(run, "finished")


def _usage_writer(
    run: WorkflowRun,
    emitter: TraceEmitter,
    context: ExecutionContext | None,
    checkpoints: dict[str, Any],
):
    """Usage rows committed atomically with the terminal state (audit A-TR-3:
    a crash between the terminal commit and a separate usage write lost the
    usage for good, because redelivery acks a finished run as a duplicate)."""
    # Completed checkpoints are never re-executed, so each is reused exactly once.
    reused = [cp for cp in checkpoints.values() if cp.status == COMPLETED]

    def write(db: Session) -> None:
        # run totals are set on the row before this runs (finish sets fields first)
        from worker.usage import replace_run_usage

        replace_run_usage(db, build_usage_events(run, list(emitter.events), reused))
        # Quota reservations this run left open (a call interrupted mid-flight)
        # are charged in full, in the same transaction as the terminal state.
        from worker.quota_ledger import settle_stale

        settle_stale(db, run_id=run.id)

    return write


def _fail(
    store: RunStore,
    lease: Lease,
    run: WorkflowRun,
    ledger: BudgetLedger,
    context: ExecutionContext | None,
    checkpoints: dict[str, Any],
    message: str,
    reason: str,
    started_at: datetime,
    emitter: TraceEmitter,
) -> bool:
    latency_ms = _elapsed_ms(started_at)
    try:
        store.finish(
            lease,
            run,
            FAILED,
            in_same_tx=_usage_writer(run, emitter, context, checkpoints),
            error_message=message,
            termination_reason=reason,
            completed_at=_now(),
            total_latency_ms=latency_ms,
            **_totals(ledger, context, checkpoints),
        )
    except LeaseLostError:
        logger.warning("run %s: lease lost while recording failure", run.id)
        return False
    emitter.emit_run_failed(message, latency_ms)
    return True


def _elapsed_ms(started_at: datetime) -> int:
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    return max(0, int((_now() - started_at).total_seconds() * 1000))


def _totals(
    ledger: BudgetLedger, context: ExecutionContext | None, checkpoints: dict[str, Any]
) -> dict[str, Any]:
    """Charge in-flight reservations, then total tokens across all attempts."""
    ledger._on_change = None  # final snapshot is written by finish()
    ledger.settle_outstanding()
    snap = ledger.snapshot()
    tin = tout = 0
    executed = context.node_usage if context is not None else {}
    for node_id, usage in executed.items():
        tin += int(usage["input_tokens"])
        tout += int(usage["output_tokens"])
    for node_id, cp in checkpoints.items():
        if node_id not in executed and cp.status == COMPLETED:
            tin += int(cp.input_tokens or 0)
            tout += int(cp.output_tokens or 0)
    return {
        "total_input_tokens": tin,
        "total_output_tokens": tout,
        "estimated_cost_usd": snap.consumed_usd,
        "budget_json": snap.as_dict(),
    }


def execute_run(
    db: Session,
    run: WorkflowRun,
    run_config: dict[str, Any] | None = None,
    emitter: TraceEmitter | None = None,
    **kwargs: Any,
) -> WorkflowRun:
    """Backward-compatible entry point: acquire a lease, execute, return the run."""
    return execute_run_under_lease(db, run, run_config, emitter, **kwargs).run
