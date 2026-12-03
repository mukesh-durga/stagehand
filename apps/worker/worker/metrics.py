"""Worker Prometheus metrics (low cardinality: no run, user or invocation ids).

Most metrics are derived from trace events in one place (``observe_event``), so
every code path that emits a trace event is instrumented consistently. Exposed
over HTTP when WORKER_METRICS_PORT is set (one port per worker process).
"""

from __future__ import annotations

import logging

from prometheus_client import Counter, Gauge, Histogram, start_http_server

logger = logging.getLogger(__name__)

_LAT = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)

RUNS = Counter("stagehand_worker_runs_total", "Runs finished by this worker", ["outcome"])
RUN_DURATION = Histogram("stagehand_run_duration_seconds", "Run wall time (first start to end)", buckets=_LAT)
QUEUE_WAIT = Histogram("stagehand_queue_wait_seconds", "Run created -> first acquired", buckets=_LAT)
NODES = Counter("stagehand_node_executions_total", "Node executions", ["node_type", "status"])
NODE_DURATION = Histogram("stagehand_node_duration_seconds", "Node execution time", ["node_type"], buckets=_LAT)
MODEL_CALLS = Counter("stagehand_model_calls_total", "Model calls", ["provider", "outcome"])
MODEL_LATENCY = Histogram("stagehand_model_latency_seconds", "Model call latency", ["provider"], buckets=_LAT)
TOKENS = Counter("stagehand_model_tokens_total", "Model tokens", ["direction"])
RETRIES = Counter("stagehand_retries_total", "Retries scheduled", ["kind"])
RATE_LIMITED = Counter("stagehand_provider_rate_limited_total", "Provider 429s", ["provider"])
BUDGET_EXCEEDED = Counter("stagehand_budget_exceeded_total", "Runs stopped by budget", ["kind"])
RECOVERIES = Counter("stagehand_run_recoveries_total", "Runs resumed by a new owner")
CHECKPOINT_REUSE = Counter("stagehand_checkpoint_reused_total", "Steps reused from checkpoints")
RECEIPT_REUSE = Counter("stagehand_tool_receipt_reused_total", "Side effects not repeated (receipt reuse)")
RECONCILIATION = Counter("stagehand_reconciliation_required_total", "Side effects needing a human")
SKIPPED = Counter("stagehand_nodes_skipped_total", "Steps skipped by routing")
LEASE_LOST = Counter("stagehand_lease_lost_total", "Lease lost (stale worker stopped)")
DEAD_LETTERS = Counter("stagehand_dead_letters_total", "Messages moved to the DLQ")
QUEUE_OUTCOMES = Counter("stagehand_queue_messages_total", "Handled queue messages", ["outcome"])
ACTIVE_RUNS = Gauge("stagehand_worker_active_runs", "Runs executing in this process")
CALLS_ABORTED = Counter("stagehand_calls_aborted_total",
                        "In-flight model/tool attempts interrupted", ["reason"])
CALLS_ABANDONED = Counter("stagehand_calls_abandoned_total",
                          "Interrupted attempts that did not stop within the grace period")
MEMORY_DEFERRALS = Counter("stagehand_worker_memory_deferrals_total",
                           "Polls that started no run because available memory was below the floor")
TRACE_SINK_FAILURES = Counter("stagehand_trace_sink_failures_total", "Trace batches a history sink refused", ["sink"])
TRACE_SPILLED = Counter("stagehand_trace_events_spilled_total",
                        "Trace events written to trace_event_spill because the sink refused them", ["sink"])
TRACE_DROPPED = Counter("stagehand_trace_events_dropped_total",
                        "Trace events dropped because the retry buffer was full", ["sink"])

_NODE_TYPES: dict[str, str] = {}


def _provider(model: str) -> str:
    if model.startswith("mock"):
        return "mock"
    if model.startswith(("gpt", "o1", "o3")):
        return "openai"
    return "ollama" if ":" in model else "other"


def observe_event(event: object) -> None:
    """Map one TraceEvent to metrics. Must never raise."""
    try:
        et = event.event_type  # type: ignore[attr-defined]
        meta = event.metadata_json or {}  # type: ignore[attr-defined]
        if et == "node_completed":
            nt = meta.get("node_type", "unknown")
            NODES.labels(nt, "completed").inc()
            NODE_DURATION.labels(nt).observe(event.latency_ms / 1000)  # type: ignore[attr-defined]
        elif et == "node_failed":
            NODES.labels(meta.get("node_type", "unknown"), "failed").inc()
        elif et == "node_skipped":
            SKIPPED.inc()
        elif et == "model_completed":
            p = _provider(event.model_name)  # type: ignore[attr-defined]
            MODEL_CALLS.labels(p, "success").inc()
            MODEL_LATENCY.labels(p).observe(event.latency_ms / 1000)  # type: ignore[attr-defined]
            TOKENS.labels("input").inc(event.input_tokens)  # type: ignore[attr-defined]
            TOKENS.labels("output").inc(event.output_tokens)  # type: ignore[attr-defined]
        elif et == "retry_scheduled":
            reason = (event.error_message or "").lower()  # type: ignore[attr-defined]
            kind = "rate_limit" if "429" in reason or "rate" in reason else "error"
            RETRIES.labels(kind).inc()
            if kind == "rate_limit":
                RATE_LIMITED.labels(_provider(event.model_name or "")).inc()  # type: ignore[attr-defined]
        elif et == "budget_exceeded":
            BUDGET_EXCEEDED.labels(meta.get("kind", "cost")).inc()
        elif et == "run_recovered":
            RECOVERIES.inc()
        elif et == "checkpoint_reused":
            CHECKPOINT_REUSE.inc()
        elif et == "tool_receipt_reused":
            RECEIPT_REUSE.inc()
        elif et == "tool_reconciliation_required":
            RECONCILIATION.inc()
    except Exception:  # noqa: BLE001 - metrics must not affect execution
        logger.debug("metrics observe failed", exc_info=True)


def start_metrics_server(port: int) -> None:
    if port:
        start_http_server(port)
        logger.info("worker metrics on :%d/metrics", port)
