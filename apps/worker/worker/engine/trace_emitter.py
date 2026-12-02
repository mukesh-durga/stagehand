"""TraceEmitter: builds trace events, publishes to Redis, inserts into ClickHouse.

Trace persistence is best-effort: a failing Redis publish or ClickHouse insert is
logged and swallowed so it never crashes a workflow run. Every emitted event is
also recorded on ``self.events`` (useful for tests and debugging).
"""

import itertools
import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from worker.engine.trace import TraceEvent, run_events_key
from worker.engine.trace_sinks import DEFAULT_LIVE_TTL_SECONDS
from worker.metrics import observe_event
from worker.security.redaction import redact, scrub_text

logger = logging.getLogger(__name__)

_TERMINAL = {"run_completed", "run_failed", "run_cancelled", "run_needs_reconciliation"}
_LIVE_TTL_SECONDS = DEFAULT_LIVE_TTL_SECONDS


class TraceEmitter:
    def __init__(
        self,
        run_id: Any,
        workflow_id: Any,
        workflow_version_id: Any,
        *,
        redis_client: Any | None = None,
        clickhouse_client: Any | None = None,
        writer: Any | None = None,
        publisher: Any | None = None,
    ) -> None:
        self.run_id = str(run_id)
        # Worker: a shared LivePublisher (asynchronous, ordered, bounded).
        # Without one, events are pushed synchronously (tests, direct callers).
        self.publisher = publisher
        self.workflow_id = str(workflow_id)
        self.workflow_version_id = str(workflow_version_id)
        self.redis_client = redis_client
        self.clickhouse_client = clickhouse_client
        # History store: a shared, batched writer (worker) or, for direct
        # callers passing only a ClickHouse client, an unbatched one.
        if writer is None and clickhouse_client is not None:
            from worker.engine.trace_sinks import BatchingWriter, ClickHouseSink

            writer = BatchingWriter([ClickHouseSink(clickhouse_client)], max_batch=1, flush_interval_s=0)
        self.writer = writer
        self.events: list[TraceEvent] = []
        # Parallel branches emit concurrently: one lock serializes append +
        # publish + insert, and ``seq`` records the emission order per emitter.
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        # Set by the orchestrator. Once the lease is known lost, this worker's
        # events are dropped: the new owner is the run's only narrator (A-DX-6).
        self.lease: Any | None = None
        self.dropped = 0

    @classmethod
    def from_run(
        cls,
        run: Any,
        *,
        redis_client: Any | None = None,
        clickhouse_client: Any | None = None,
        writer: Any | None = None,
        publisher: Any | None = None,
    ) -> "TraceEmitter":
        return cls(
            run.id,
            run.workflow_id,
            run.workflow_version_id,
            redis_client=redis_client,
            clickhouse_client=clickhouse_client,
            writer=writer,
            publisher=publisher,
        )

    def emit(
        self,
        event_type: str,
        status: str,
        *,
        node_id: str = "",
        latency_ms: int = 0,
        error_message: str = "",
        metadata: dict[str, Any] | None = None,
        model_name: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        tool_name: str = "",
        retry_count: int = 0,
    ) -> TraceEvent:
        with self._lock:
            if self.lease is not None and self.lease.lost.is_set():
                self.dropped += 1
                return TraceEvent(
                    event_id=str(uuid.uuid4()), run_id=self.run_id, workflow_id=self.workflow_id,
                    workflow_version_id=self.workflow_version_id, node_id=node_id,
                    event_type=event_type, status=status, timestamp=datetime.now(timezone.utc),
                    metadata_json={"suppressed": "lease_lost"},
                )
            return self._emit_locked(
                event_type, status, node_id=node_id, latency_ms=latency_ms,
                error_message=error_message, metadata=metadata, model_name=model_name,
                input_tokens=input_tokens, output_tokens=output_tokens,
                estimated_cost_usd=estimated_cost_usd, tool_name=tool_name,
                retry_count=retry_count,
            )

    def _emit_locked(
        self,
        event_type: str,
        status: str,
        *,
        node_id: str,
        latency_ms: int,
        error_message: str,
        metadata: dict[str, Any] | None,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        estimated_cost_usd: float,
        tool_name: str,
        retry_count: int,
    ) -> TraceEvent:
        # Traces are broadcast and copied to analytics: never carry secrets.
        meta = redact(dict(metadata or {}))
        meta.setdefault("seq", next(self._seq))
        if self.lease is not None:
            # Which ownership epoch narrated this event: readers can tell a
            # superseded owner's late events from the current owner's.
            meta.setdefault("fencing_token", self.lease.fencing_token)
        error_message = scrub_text(error_message)[0] if error_message else error_message
        event = TraceEvent(
            event_id=str(uuid.uuid4()),
            run_id=self.run_id,
            workflow_id=self.workflow_id,
            workflow_version_id=self.workflow_version_id,
            node_id=node_id,
            event_type=event_type,
            status=status,
            timestamp=datetime.now(timezone.utc),
            latency_ms=latency_ms,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=estimated_cost_usd,
            tool_name=tool_name,
            retry_count=retry_count,
            error_message=error_message,
            metadata_json=meta,
        )
        self.events.append(event)
        self._publish(event)
        self._store(event)
        return event

    def _publish(self, event: TraceEvent) -> None:
        if self.publisher is not None:
            self.publisher.publish(run_events_key(self.run_id), event.model_dump_json(),
                                   event.event_type in _TERMINAL)
            return
        if self.redis_client is None:
            return
        try:
            key = run_events_key(self.run_id)
            self.redis_client.rpush(key, event.model_dump_json())
            if event.event_type in _TERMINAL:
                # The live list is for streaming; history lives in the trace
                # store. Expire it so Redis memory stays bounded.
                self.redis_client.expire(key, _LIVE_TTL_SECONDS)
        except Exception:  # noqa: BLE001 - trace publish is best-effort
            logger.warning("failed to publish trace event to Redis", exc_info=True)

    def _store(self, event: TraceEvent) -> None:
        observe_event(event)
        if self.writer is None:
            return
        try:
            self.writer.add(event)
        except Exception:  # noqa: BLE001 - trace storage is best-effort
            logger.warning("failed to buffer trace event", exc_info=True)

    # --- typed helpers ---

    def emit_run_started(self) -> TraceEvent:
        return self.emit("run_started", "running")

    def emit_node_started(self, node_id: str) -> TraceEvent:
        return self.emit("node_started", "running", node_id=node_id)

    def emit_node_completed(
        self, node_id: str, latency_ms: int, metadata: dict[str, Any] | None = None
    ) -> TraceEvent:
        return self.emit(
            "node_completed", "success", node_id=node_id, latency_ms=latency_ms, metadata=metadata
        )

    def emit_node_failed(
        self,
        node_id: str,
        error_message: str,
        latency_ms: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> TraceEvent:
        return self.emit(
            "node_failed",
            "failed",
            node_id=node_id,
            error_message=error_message,
            latency_ms=latency_ms,
            metadata=metadata,
        )

    def emit_run_completed(self, latency_ms: int) -> TraceEvent:
        return self.emit("run_completed", "success", latency_ms=latency_ms)

    def emit_run_failed(self, error_message: str, latency_ms: int = 0) -> TraceEvent:
        return self.emit(
            "run_failed", "failed", error_message=error_message, latency_ms=latency_ms
        )

    def emit_run_cancelled(self, reason: str, latency_ms: int = 0) -> TraceEvent:
        return self.emit("run_cancelled", "cancelled", error_message=reason, latency_ms=latency_ms)

    # --- model events (Milestone 9) ---

    def emit_model_called(
        self, node_id: str, model_name: str, metadata: dict[str, Any] | None = None
    ) -> TraceEvent:
        return self.emit(
            "model_called", "running", node_id=node_id, model_name=model_name, metadata=metadata
        )

    def emit_model_completed(
        self,
        node_id: str,
        model_name: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        latency_ms: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> TraceEvent:
        return self.emit(
            "model_completed",
            "success",
            node_id=node_id,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=estimated_cost_usd,
            latency_ms=latency_ms,
            metadata=metadata,
        )

    # --- tool events (Milestone 9) ---

    def emit_tool_called(
        self, node_id: str, tool_name: str, metadata: dict[str, Any] | None = None
    ) -> TraceEvent:
        return self.emit(
            "tool_called", "running", node_id=node_id, tool_name=tool_name, metadata=metadata
        )

    def emit_tool_completed(
        self,
        node_id: str,
        tool_name: str,
        *,
        latency_ms: int = 0,
        metadata: dict[str, Any] | None = None,
    ) -> TraceEvent:
        return self.emit(
            "tool_completed",
            "success",
            node_id=node_id,
            tool_name=tool_name,
            latency_ms=latency_ms,
            metadata=metadata,
        )

    def emit_tool_failed(
        self, node_id: str, tool_name: str, error_message: str, *, latency_ms: int = 0
    ) -> TraceEvent:
        return self.emit(
            "tool_failed",
            "failed",
            node_id=node_id,
            tool_name=tool_name,
            error_message=error_message,
            latency_ms=latency_ms,
        )

    # --- retry / fallback events (Milestone 10) ---

    def emit_retry_scheduled(
        self,
        node_id: str,
        *,
        attempt: int,
        max_retries: int,
        reason: str = "",
        next_delay_ms: int = 0,
        model_name: str = "",
        tool_name: str = "",
    ) -> TraceEvent:
        return self.emit(
            "retry_scheduled",
            "running",
            node_id=node_id,
            model_name=model_name,
            tool_name=tool_name,
            error_message=reason[:300],
            metadata={
                "attempt": attempt,
                "max_retries": max_retries,
                "next_delay_ms": next_delay_ms,
            },
        )

    def emit_fallback_used(
        self, node_id: str, *, fallback_model: str, reason: str = ""
    ) -> TraceEvent:
        return self.emit(
            "fallback_used",
            "running",
            node_id=node_id,
            model_name=fallback_model,
            error_message=reason[:300],
            metadata={"fallback_model": fallback_model},
        )

    # --- routing events (Milestone 15) ---

    def emit_routing_decision(
        self,
        node_id: str,
        *,
        route_key: str,
        policy: str,
        selected_model: str,
        candidate_models: list[str],
        ucb_scores: dict[str, float] | None = None,
        reason: str = "",
        exploration_weight: float = 1.0,
        policy_params: dict[str, Any] | None = None,
        arms: dict[str, Any] | None = None,
    ) -> TraceEvent:
        return self.emit(
            "routing_decision",
            "running",
            node_id=node_id,
            model_name=selected_model,
            metadata={
                "route_key": route_key,
                "policy": policy,
                "selected_model": selected_model,
                "candidate_models": candidate_models,
                "ucb_scores": ucb_scores or {},
                "reason": reason,
                "exploration_weight": exploration_weight,
                "policy_params": policy_params or {},
                "arms": arms or {},
            },
        )

    # --- budget events (runtime upgrade phase 1) ---

    def emit_budget_warning(self, snapshot: dict[str, Any]) -> TraceEvent:
        return self.emit(
            "budget_warning",
            "running",
            estimated_cost_usd=float(snapshot.get("consumed_usd") or 0.0),
            metadata={"budget": snapshot},
        )

    def emit_budget_exceeded(
        self,
        *,
        node_id: str,
        kind: str,
        requested: float,
        available: float,
        limit: float,
        snapshot: dict[str, Any],
    ) -> TraceEvent:
        return self.emit(
            "budget_exceeded",
            "failed",
            node_id=node_id,
            estimated_cost_usd=float(snapshot.get("consumed_usd") or 0.0),
            error_message=f"{kind} budget exceeded",
            metadata={
                "kind": kind,
                "requested": requested,
                "available": available,
                "limit": limit,
                "budget": snapshot,
            },
        )

    # --- durable execution events (runtime upgrade phase 2) ---

    def emit_run_recovered(
        self,
        *,
        attempt: int,
        fencing_token: int,
        worker_id: str,
        completed_checkpoints: list[str],
    ) -> TraceEvent:
        return self.emit(
            "run_recovered",
            "running",
            retry_count=max(0, attempt - 1),
            metadata={
                "attempt": attempt,
                "fencing_token": fencing_token,
                "worker_id": worker_id,
                "completed_checkpoints": completed_checkpoints,
            },
        )

    def emit_checkpoint_reused(
        self, node_id: str, *, attempt: int, worker_id: str
    ) -> TraceEvent:
        return self.emit(
            "checkpoint_reused",
            "success",
            node_id=node_id,
            metadata={"checkpoint_attempts": attempt, "completed_by": worker_id},
        )

    # --- tool safety events (runtime upgrade phase 3) ---

    def emit_tool_receipt_reused(
        self, node_id: str, tool_name: str, *, receipt_id: str, input_changed: bool = False
    ) -> TraceEvent:
        return self.emit(
            "tool_receipt_reused",
            "success",
            node_id=node_id,
            tool_name=tool_name,
            metadata={"receipt_id": receipt_id, "input_changed": input_changed},
        )

    def emit_tool_reconciliation_required(
        self, node_id: str, tool_name: str, *, receipt_id: str, reason: str
    ) -> TraceEvent:
        return self.emit(
            "tool_reconciliation_required",
            "failed",
            node_id=node_id,
            tool_name=tool_name,
            error_message=reason[:300],
            metadata={"receipt_id": receipt_id},
        )

    def emit_run_needs_reconciliation(self, reason: str, latency_ms: int = 0) -> TraceEvent:
        return self.emit(
            "run_needs_reconciliation", "paused", error_message=reason[:300], latency_ms=latency_ms
        )

    # --- control flow (runtime upgrade phase 8) ---

    def emit_branch_selected(
        self,
        node_id: str,
        *,
        selected: list[str],
        evaluations: dict[str, bool],
        default_used: bool,
    ) -> TraceEvent:
        return self.emit(
            "branch_selected",
            "success",
            node_id=node_id,
            metadata={"selected": selected, "evaluations": evaluations, "default_used": default_used},
        )

    def emit_node_skipped(self, node_id: str, *, reason: str) -> TraceEvent:
        return self.emit("node_skipped", "skipped", node_id=node_id, metadata={"reason": reason})
