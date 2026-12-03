"""Durable trace persistence: batched sinks for ClickHouse and Postgres.

Two delivery paths with different guarantees:

* **Live stream (Redis list)** — what the WebSocket and the builder's live view
  read. The worker hands events to one ``LivePublisher`` thread per process,
  which pushes them in order through pipelines; terminal events wait until
  they are pushed. (Direct callers without a publisher push synchronously.)
* **Analytics/history store (ClickHouse or Postgres)** — events are buffered and
  written in batches (``TRACE_BATCH_SIZE`` events or every
  ``TRACE_FLUSH_INTERVAL_MS``), and synchronously on terminal run events.

Guarantee: trace persistence is *eventually consistent* with run state, and a
history-store outage does not lose events (Phase 59):

* A batch ClickHouse refuses (e.g. while it restarts) is written to the
  Postgres ``trace_event_spill`` table. The API merges spilled rows into a
  run's history, and ``SpillDrainer`` moves them back into ClickHouse once it
  accepts writes again.
* If the spill write fails too (Postgres also down), the batch is kept in a
  bounded in-memory retry buffer and retried on later flushes. Only when that
  buffer is full are the oldest events dropped, counted and logged at ERROR.
* A hard process crash can still lose the unflushed buffer (bounded by the
  flush interval) and the retry buffer; those events remain in the Redis live
  list until it expires.

Inserts are idempotent per ``event_id`` (Postgres ``ON CONFLICT DO NOTHING``;
reads de-duplicate ClickHouse rows and spilled rows by ``event_id``), so a
retried flush or a re-drained batch cannot show an event twice.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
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


class SinkUnavailable(RuntimeError):
    """Raised without contacting the store while its circuit breaker is open."""


class ClickHouseSink:
    """ClickHouse writer with a circuit breaker.

    After a failed insert, further writes fail fast (``SinkUnavailable``) for a
    cool-down that doubles up to ``max_cooldown_s``, so an outage costs each
    terminal flush (which runs on the run thread) a spill write, not a connect
    timeout. The first success closes the breaker."""

    name = "clickhouse"

    def __init__(self, client: Any, *, cooldown_s: float = 2.0, max_cooldown_s: float = 60.0) -> None:
        self.client = client
        self.base_cooldown_s = cooldown_s
        self.max_cooldown_s = max_cooldown_s
        self._cooldown_s = cooldown_s
        self._open_until = 0.0

    def write(self, events: Sequence[TraceEvent]) -> None:
        from worker.clickhouse import TRACE_COLUMNS, TRACE_TABLE, _event_to_row

        if time.monotonic() < self._open_until:
            raise SinkUnavailable("clickhouse circuit open")
        try:
            self.client.insert(TRACE_TABLE, [_event_to_row(e) for e in events], column_names=TRACE_COLUMNS)
        except Exception:
            self._open_until = time.monotonic() + self._cooldown_s
            self._cooldown_s = min(self._cooldown_s * 2, self.max_cooldown_s)
            raise
        self._cooldown_s = self.base_cooldown_s
        self._open_until = 0.0


class LazyClickHouseClient:
    """Connects on first use. Used when ClickHouse is enabled but unreachable at
    worker start (e.g. restarting), so the worker does not disable trace history
    for its whole lifetime. ``insert`` raises while ClickHouse is still down."""

    def __init__(self, factory: Any) -> None:
        self._factory = factory
        self._client: Any | None = None
        self._lock = threading.Lock()

    def _get(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._factory()
            return self._client

    def insert(self, *args: Any, **kwargs: Any) -> Any:
        return self._get().insert(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


_PG_COLUMNS = ("event_id", "run_id", "workflow_id", "workflow_version_id", "node_id", "event_type",
               "status", "timestamp", "latency_ms", "model_name", "input_tokens", "output_tokens",
               "estimated_cost_usd", "tool_name", "retry_count", "error_message", "metadata_json")
_PG_ROW = "(" + ", ".join(f":{c}_{{i}}" if c != "metadata_json" else "CAST(:metadata_json_{i} AS jsonb)"
                          for c in _PG_COLUMNS) + ")"


def _pg_multirow_insert(n: int, table: str = "trace_events_pg") -> Any:
    """One INSERT with ``n`` VALUES rows: a single round trip per batch.

    Phase 21: ``conn.execute(text, [rows])`` is an ``executemany``, which
    psycopg2 runs as one round trip PER ROW, synchronously in the run thread
    at the terminal flush. Same rows, same ``ON CONFLICT DO NOTHING``."""
    values = ",\n".join(_PG_ROW.replace("{i}", str(i)) for i in range(n))
    return text(f"INSERT INTO {table} ({', '.join(_PG_COLUMNS)}) VALUES {values} "
                "ON CONFLICT (event_id) DO NOTHING")


PG_TRACE_TABLES = ("trace_events_pg", "trace_event_spill")


class PostgresSink:
    """Writes to an API-owned Postgres trace table.

    ``trace_events_pg`` is the trace store when ClickHouse is off;
    ``trace_event_spill`` holds batches ClickHouse refused (see module doc)."""

    name = "postgres"
    max_rows_per_statement = 500  # keeps statements (and bind counts) bounded

    def __init__(self, engine: Engine, table: str = "trace_events_pg") -> None:
        if table not in PG_TRACE_TABLES:
            raise ValueError(f"unknown trace table {table!r}")
        self.engine = engine
        self.table = table
        if table != "trace_events_pg":
            self.name = f"postgres:{table}"

    def write(self, events: Sequence[TraceEvent]) -> None:
        with self.engine.begin() as conn:  # its own short transaction
            for start in range(0, len(events), self.max_rows_per_statement):
                chunk = events[start:start + self.max_rows_per_statement]
                params: dict[str, Any] = {}
                for i, e in enumerate(chunk):
                    row = e.model_dump()
                    row["metadata_json"] = json.dumps(e.metadata_json, default=str)
                    params.update({f"{c}_{i}": row[c] for c in _PG_COLUMNS})
                conn.execute(_pg_multirow_insert(len(chunk), self.table), params)


class BatchingWriter:
    """Buffers events and flushes them to every sink in batches.

    A background thread flushes on the interval; ``add`` flushes immediately
    when the batch is full or the event is terminal; ``close`` flushes the rest.
    A sink failure never blocks or fails a run. The batch goes to ``spill``
    (if given) instead; if that fails as well it waits in a bounded per-sink
    retry buffer (``max_retry_events``) and is retried on later flushes.
    ``drainer`` (optional) is called from the flush thread every
    ``drain_interval_s`` to move spilled events back to the primary store.
    """

    def __init__(
        self, sinks: list[Any], *, max_batch: int = 100, flush_interval_s: float = 0.5,
        spill: Any | None = None, max_retry_events: int = 20_000,
        drainer: Any | None = None, drain_interval_s: float = 30.0,
    ) -> None:
        self.sinks = sinks
        self.max_batch = max_batch
        self.flush_interval_s = flush_interval_s
        self.spill = spill
        self.max_retry_events = max_retry_events
        self.drainer = drainer
        self.drain_interval_s = drain_interval_s
        self._next_drain = 0.0
        self._buf: list[TraceEvent] = []
        # sink name -> events that neither the sink nor the spill accepted yet
        self._retry: dict[str, deque[TraceEvent]] = {}
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._stop = threading.Event()
        self.flushed = 0
        self.failed_batches = 0
        self.spilled = 0
        self.dropped = 0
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
            for sink in self.sinks:
                pending = self._retry.get(sink.name)
                if not batch and not pending:
                    continue
                # Earlier undelivered events first, so per-sink order is kept.
                events = [*pending, *batch] if pending else batch
                if pending:
                    pending.clear()
                self._deliver(sink, events)
            self.flushed += len(batch)

    def _deliver(self, sink: Any, events: list[TraceEvent]) -> None:
        try:
            sink.write(events)
            return
        except Exception:  # noqa: BLE001 - never fail a run on trace persistence
            self.failed_batches += 1
            _metric("TRACE_SINK_FAILURES", sink.name)
            logger.warning("trace sink %s failed (%d events)", sink.name, len(events), exc_info=True)
        if self.spill is not None and self.spill is not sink:
            try:
                self.spill.write(events)
                self.spilled += len(events)
                _metric("TRACE_SPILLED", sink.name, len(events))
                logger.warning("trace sink %s unavailable: %d events spilled to %s",
                               sink.name, len(events), self.spill.name)
                return
            except Exception:  # noqa: BLE001
                logger.warning("trace spill %s failed too (%d events)", self.spill.name, len(events),
                               exc_info=True)
        q = self._retry.setdefault(sink.name, deque())
        q.extend(events)
        overflow = len(q) - self.max_retry_events
        if overflow > 0:
            for _ in range(overflow):
                q.popleft()
            self.dropped += overflow
            _metric("TRACE_DROPPED", sink.name, overflow)
            logger.error("trace retry buffer for %s full: dropped %d oldest events", sink.name, overflow)

    def pending_retry(self) -> int:
        return sum(len(q) for q in self._retry.values())

    def _maybe_drain(self) -> None:
        if self.drainer is None or time.monotonic() < self._next_drain:
            return
        self._next_drain = time.monotonic() + self.drain_interval_s
        try:
            self.drainer.drain()
        except Exception:  # noqa: BLE001 - retried on the next interval
            logger.warning("trace spill drain failed", exc_info=True)

    def _loop(self) -> None:
        while not self._stop.wait(self.flush_interval_s):
            self.flush()
            self._maybe_drain()

    def close(self) -> None:
        self._stop.set()
        self.flush()


def _metric(name: str, sink: str, amount: int = 1) -> None:
    try:
        from worker import metrics

        getattr(metrics, name).labels(sink).inc(amount)
    except Exception:  # noqa: BLE001 - metrics must never break persistence
        pass


class SpillDrainer:
    """Moves events from ``trace_event_spill`` back into ClickHouse.

    Each pass locks up to ``batch`` of the oldest spilled rows (``FOR UPDATE
    SKIP LOCKED``, so several workers never drain the same rows), inserts them
    into ClickHouse, then deletes them in the same Postgres transaction. If
    the ClickHouse insert fails the transaction rolls back and the rows stay.
    If the delete's commit fails after the insert, the rows are inserted again
    on the next pass; reads de-duplicate by ``event_id``, but ClickHouse
    analytics can count such an event twice until a merge (documented).
    """

    def __init__(self, engine: Engine, clickhouse_sink: Any, *, batch: int = 500, max_batches: int = 20,
                 run_ids: list[str] | None = None) -> None:
        self.engine = engine
        self.run_ids = run_ids  # restrict to these runs (tests); None = all
        self.sink = clickhouse_sink
        self.batch = batch
        self.max_batches = max_batches
        self.drained = 0

    def drain(self) -> int:
        moved = 0
        for _ in range(self.max_batches):
            with self.engine.begin() as conn:
                where = "WHERE run_id = ANY(CAST(:runs AS uuid[])) " if self.run_ids is not None else ""
                rows = conn.execute(text(
                    f"SELECT {', '.join(_PG_COLUMNS)} FROM trace_event_spill {where}"
                    "ORDER BY spilled_at, timestamp LIMIT :n FOR UPDATE SKIP LOCKED"),
                    {"n": self.batch, "runs": self.run_ids}).mappings().all()
                if not rows:
                    break
                events = [TraceEvent(**{**dict(r), "run_id": str(r["run_id"]), "workflow_id": str(r["workflow_id"]),
                                        "workflow_version_id": str(r["workflow_version_id"]),
                                        "metadata_json": r["metadata_json"] or {}}) for r in rows]
                self.sink.write(events)  # raises -> rollback, rows stay spilled
                conn.execute(text("DELETE FROM trace_event_spill WHERE event_id = ANY(:ids)"),
                             {"ids": [r["event_id"] for r in rows]})
            moved += len(rows)
            if len(rows) < self.batch:
                break
        if moved:
            self.drained += moved
            logger.info("drained %d spilled trace events back to %s", moved, self.sink.name)
        return moved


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
