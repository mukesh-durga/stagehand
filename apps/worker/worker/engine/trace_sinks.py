"""Durable trace persistence: batched sinks for ClickHouse and Postgres.

Two delivery paths with different guarantees:

* **Live stream (Redis list)** — what the WebSocket and the builder's live view
  read. The worker hands events to one ``LivePublisher`` thread per process,
  which pushes them in order through pipelines; terminal events wait until
  they are pushed. (Direct callers without a publisher push synchronously.)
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

# How long a run's live list outlives its terminal (or pause) event. It only
# serves late WebSocket (re)connects; an expired list ends the socket with
# "end" or "stream_reset" and the client reads history from the trace store.
# Redis holds about rate x TTL x ~14 KB (Phase 24: 24 h at 17 runs/s would be
# ~20 GB, on an unbounded Redis). LIVE_EVENTS_TTL_SECONDS overrides it.
DEFAULT_LIVE_TTL_SECONDS = 15 * 60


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


_PG_COLUMNS = ("event_id", "run_id", "workflow_id", "workflow_version_id", "node_id", "event_type",
               "status", "timestamp", "latency_ms", "model_name", "input_tokens", "output_tokens",
               "estimated_cost_usd", "tool_name", "retry_count", "error_message", "metadata_json")
_PG_ROW = "(" + ", ".join(f":{c}_{{i}}" if c != "metadata_json" else "CAST(:metadata_json_{i} AS jsonb)"
                          for c in _PG_COLUMNS) + ")"


def _pg_multirow_insert(n: int) -> Any:
    """One INSERT with ``n`` VALUES rows: a single round trip per batch.

    Phase 21: ``conn.execute(text, [rows])`` is an ``executemany``, which
    psycopg2 runs as one round trip PER ROW, synchronously in the run thread
    at the terminal flush. Same rows, same ``ON CONFLICT DO NOTHING``."""
    values = ",\n".join(_PG_ROW.replace("{i}", str(i)) for i in range(n))
    return text(f"INSERT INTO trace_events_pg ({', '.join(_PG_COLUMNS)}) VALUES {values} "
                "ON CONFLICT (event_id) DO NOTHING")


class PostgresSink:
    """Writes to the API-owned ``trace_events_pg`` table (used when ClickHouse is off)."""

    name = "postgres"
    max_rows_per_statement = 500  # keeps statements (and bind counts) bounded

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def write(self, events: Sequence[TraceEvent]) -> None:
        with self.engine.begin() as conn:  # its own short transaction
            for start in range(0, len(events), self.max_rows_per_statement):
                chunk = events[start:start + self.max_rows_per_statement]
                params: dict[str, Any] = {}
                for i, e in enumerate(chunk):
                    row = e.model_dump()
                    row["metadata_json"] = json.dumps(e.metadata_json, default=str)
                    params.update({f"{c}_{i}": row[c] for c in _PG_COLUMNS})
                conn.execute(_pg_multirow_insert(len(chunk)), params)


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


class LivePublisher:
    """Pushes live trace events to Redis off the run threads (Phase 21).

    Before, every event cost the run thread one synchronous RPUSH round trip
    (18 per 3-step run). Now events go into a bounded FIFO, and one thread
    sends them in pipelines.
    - **Order:** one consumer, FIFO, so per-run order is unchanged.
    - **Bounded:** at most ``max_pending`` events wait. When Redis is slow, a
      producer blocks up to ``put_timeout_s`` (back-pressure); after that the
      event is dropped and counted. The live stream was already best-effort:
      errors were logged and skipped.
    - **Terminal events** wait until they are pushed (``flush``), so a
      finished run's stream ends promptly and in order.
    """

    def __init__(self, redis_client: Any, *, max_pending: int = 10_000, max_batch: int = 200,
                 put_timeout_s: float = 1.0, live_ttl_s: int = DEFAULT_LIVE_TTL_SECONDS) -> None:
        import queue

        self.redis = redis_client
        self.max_batch = max_batch
        self.put_timeout_s = put_timeout_s
        self.live_ttl_s = live_ttl_s
        self._q: queue.Queue[tuple[str, str, bool] | None] = queue.Queue(maxsize=max_pending)
        self._idle = threading.Condition()
        self._outstanding = 0
        self.published = 0
        self.dropped = 0
        self.failed_batches = 0
        self._thread = threading.Thread(target=self._loop, name="trace-live", daemon=True)
        self._thread.start()

    def publish(self, key: str, payload: str, terminal: bool) -> None:
        import queue

        with self._idle:
            self._outstanding += 1
        try:
            self._q.put((key, payload, terminal), timeout=self.put_timeout_s)
        except queue.Full:
            with self._idle:
                self._outstanding -= 1
                self._idle.notify_all()
            self.dropped += 1
            logger.warning("live trace buffer full; event dropped (history store unaffected)")
            return
        if terminal:
            self.flush(timeout_s=2.0)

    def flush(self, timeout_s: float = 5.0) -> bool:
        """Wait until every event handed over so far has been sent (or failed)."""
        with self._idle:
            return self._idle.wait_for(lambda: self._outstanding == 0, timeout=timeout_s)

    def _loop(self) -> None:
        import queue

        while True:
            item = self._q.get()
            if item is None:
                return
            batch = [item]
            while len(batch) < self.max_batch:
                try:
                    nxt = self._q.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self._send(batch)
                    return
                batch.append(nxt)
            self._send(batch)

    def _send(self, batch: list[tuple[str, str, bool]]) -> None:
        try:
            pipe = self.redis.pipeline(transaction=False)
            for key, payload, terminal in batch:
                pipe.rpush(key, payload)
                if terminal:
                    pipe.expire(key, self.live_ttl_s)
            pipe.execute()
            self.published += len(batch)
        except Exception:  # noqa: BLE001 - the live stream is best-effort
            self.failed_batches += 1
            logger.warning("failed to publish %d live trace events", len(batch), exc_info=True)
        finally:
            with self._idle:
                self._outstanding -= len(batch)
                self._idle.notify_all()

    def close(self, timeout_s: float = 5.0) -> None:
        self.flush(timeout_s)
        self._q.put(None)
        self._thread.join(timeout=timeout_s)
