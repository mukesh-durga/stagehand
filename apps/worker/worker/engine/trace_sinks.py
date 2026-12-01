"""Durable trace persistence: batched sinks for ClickHouse and Postgres.

Two delivery paths with different guarantees:

* **Live stream (Redis list)** — every event is pushed immediately; this is what
  the WebSocket and the builder's live view read.
* **Analytics/history store (ClickHouse or Postgres)** — events are buffered and
  written in batches (``TRACE_BATCH_SIZE`` events or every
  ``TRACE_FLUSH_INTERVAL_MS``), and synchronously on terminal run events.

Guarantee: trace persistence is best-effort and *eventually consistent* with run
state. A hard process crash can lose at most the unflushed buffer (bounded by
the flush interval) from the history store; those events remain in the Redis
list until it expires. Inserts are idempotent per ``event_id`` (Postgres
``ON CONFLICT DO NOTHING``; retrieval de-duplicates for ClickHouse), so a retried
flush cannot create duplicates.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.engine.trace import TraceEvent

logger = logging.getLogger(__name__)

TERMINAL_EVENTS = {"run_completed", "run_failed", "run_cancelled", "run_needs_reconciliation"}


class TraceSink(Protocol):
    name: str

    def write(self, events: Sequence[TraceEvent]) -> None: ...


class ClickHouseSink:
    name = "clickhouse"

    def __init__(self, client: Any) -> None:
        self.client = client

    def write(self, events: Sequence[TraceEvent]) -> None:
        from worker.clickhouse import TRACE_COLUMNS, TRACE_TABLE, _event_to_row

        self.client.insert(TRACE_TABLE, [_event_to_row(e) for e in events], column_names=TRACE_COLUMNS)


_PG_INSERT = text(
    """
    INSERT INTO trace_events_pg (event_id, run_id, workflow_id, workflow_version_id, node_id,
        event_type, status, timestamp, latency_ms, model_name, input_tokens, output_tokens,
        estimated_cost_usd, tool_name, retry_count, error_message, metadata_json)
    VALUES (:event_id, :run_id, :workflow_id, :workflow_version_id, :node_id, :event_type,
        :status, :timestamp, :latency_ms, :model_name, :input_tokens, :output_tokens,
        :estimated_cost_usd, :tool_name, :retry_count, :error_message, CAST(:metadata_json AS jsonb))
    ON CONFLICT (event_id) DO NOTHING
    """
)


class PostgresSink:
    """Writes to the API-owned ``trace_events_pg`` table (used when ClickHouse is off)."""

    name = "postgres"

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def write(self, events: Sequence[TraceEvent]) -> None:
        rows = []
        for e in events:
            row = e.model_dump()
            row["metadata_json"] = json.dumps(e.metadata_json, default=str)
            rows.append(row)
        with self.engine.begin() as conn:  # its own short transaction
            conn.execute(_PG_INSERT, rows)


class BatchingWriter:
    """Buffers events and flushes them to every sink in batches.

    A background thread flushes on the interval; ``add`` flushes immediately
    when the batch is full or the event is terminal; ``close`` flushes the rest.
    Sink failures are logged and the batch is dropped (never blocks a run).
    """

    def __init__(
        self, sinks: list[Any], *, max_batch: int = 100, flush_interval_s: float = 0.5
    ) -> None:
        self.sinks = sinks
        self.max_batch = max_batch
        self.flush_interval_s = flush_interval_s
        self._buf: list[TraceEvent] = []
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._stop = threading.Event()
        self.flushed = 0
        self.failed_batches = 0
        self._thread: threading.Thread | None = None
        if flush_interval_s > 0:
            self._thread = threading.Thread(target=self._loop, name="trace-flush", daemon=True)
            self._thread.start()

    def add(self, event: TraceEvent) -> None:
        with self._lock:
            self._buf.append(event)
            full = len(self._buf) >= self.max_batch
        if full or event.event_type in TERMINAL_EVENTS:
            self.flush()

    def flush(self) -> None:
        with self._flush_lock:  # one flush at a time keeps batches ordered
            with self._lock:
                batch, self._buf = self._buf, []
            if not batch:
                return
            for sink in self.sinks:
                try:
                    sink.write(batch)
                except Exception:  # noqa: BLE001 - persistence is best-effort
                    self.failed_batches += 1
                    logger.warning("trace sink %s failed (%d events)", sink.name, len(batch), exc_info=True)
            self.flushed += len(batch)

    def _loop(self) -> None:
        while not self._stop.wait(self.flush_interval_s):
            self.flush()

    def close(self) -> None:
        self._stop.set()
        self.flush()
