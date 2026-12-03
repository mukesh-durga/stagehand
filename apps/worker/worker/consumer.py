"""Durable worker: consume run jobs from a Redis Stream consumer group.

Per message:
  1. dead-letter if delivered more than ``max_deliveries`` times;
  2. acquire the run lease in Postgres (conditional UPDATE + fencing token);
     a run that is already terminal is a duplicate delivery -> XACK;
     a run leased by a live worker -> leave pending (reclaimed later if needed);
  3. execute under the lease with a heartbeat thread that renews the lease and
     resets the message's idle time;
  4. XACK only after the run's terminal state is durably written.

Crashes at any point leave either the lease (expires) or the pending message
(reclaimed by XAUTOCLAIM), or both; the outbox sweeper (``dispatcher``) covers
the remaining gaps (lost XADD, lost messages for orphaned runs).
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Any

import redis
import redis.exceptions
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from worker import faults
from worker.clickhouse import ensure_trace_table, get_clickhouse
from worker.config import Settings, get_settings
from worker.db import SessionLocal, session_scope
from worker.dispatcher import sweep
from worker.engine.errors import InvalidJobError
from worker.engine.orchestrator import (
    default_worker_id,
    execute_run,
    execute_run_under_lease,
)
from worker.engine.run_state import DEAD_LETTERED, NEEDS_RECONCILIATION, TERMINAL_STATES
from worker.engine.run_store import Lease, LeaseLostError, RunStore, finished_under_lease, renew_lease
from worker import metrics
from worker.engine.trace_emitter import TraceEmitter
from worker.engine.trace_sinks import BatchingWriter, ClickHouseSink, LivePublisher, PostgresSink, SpillDrainer
from worker.models import WorkflowRun
from worker.lanes import LaneQueue
from worker.queue import QueueMessage, RunQueue

logger = logging.getLogger(__name__)

# Legacy list key (pre-streams). Kept for reference; no longer consumed.
RUN_QUEUE_KEY = "queue:workflow_runs"

_UNSET = object()


def _build_clickhouse() -> Any | None:
    """ClickHouse client, or None when disabled/unavailable (traces then skip it)."""
    if not get_settings().clickhouse_enabled:
        logger.info("ClickHouse disabled (CLICKHOUSE_ENABLED=false); skipping")
        return None
    def connect() -> Any:
        client = get_clickhouse()
        ensure_trace_table(client)
        return client

    try:
        return connect()
    except Exception:  # noqa: BLE001
        # Phase 59: before, the worker disabled ClickHouse for its lifetime and
        # wrote history to trace_events_pg, which the API does not read in
        # ClickHouse mode. Now it connects lazily; until then batches spill to
        # trace_event_spill, which the API merges into run histories.
        logger.warning("ClickHouse unavailable at start; will connect on first trace write", exc_info=True)
        from worker.engine.trace_sinks import LazyClickHouseClient

        return LazyClickHouseClient(connect)


WORKER_REGISTRY_PREFIX = "stagehand:workers:"


def available_memory_mb() -> int | None:
    """MemAvailable from /proc/meminfo (Linux), or None where it is not readable."""
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _build_writer(settings: Settings, clickhouse: Any | None) -> BatchingWriter:
    sinks: list[Any] = []
    spill = drainer = None
    if clickhouse is not None:
        ch = ClickHouseSink(clickhouse)
        sinks.append(ch)
        if settings.trace_spill_enabled:
            from worker.db import engine

            spill = PostgresSink(engine, table="trace_event_spill")
            drainer = SpillDrainer(engine, ch)
    if settings.trace_storage == "postgres" or (clickhouse is None and settings.trace_pg_fallback):
        from worker.db import engine

        sinks.append(PostgresSink(engine))
    return BatchingWriter(
        sinks,
        max_batch=settings.trace_batch_size,
        flush_interval_s=settings.trace_flush_interval_ms / 1000,
        spill=spill,
        max_retry_events=settings.trace_retry_buffer_events,
        drainer=drainer,
        drain_interval_s=settings.trace_spill_drain_interval_s,
    )


def _observe_run(run: WorkflowRun) -> None:
    metrics.RUNS.labels(run.status).inc()
    if run.started_at and run.created_at:
        metrics.QUEUE_WAIT.observe(max(0.0, (run.started_at - run.created_at).total_seconds()))
    if run.total_latency_ms is not None:
        metrics.RUN_DURATION.observe(run.total_latency_ms / 1000)


def parse_job(raw: str) -> dict[str, Any]:
    """Parse and minimally validate a raw job payload."""
    try:
        job = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidJobError(f"Job is not valid JSON: {exc}") from exc
    if not isinstance(job, dict) or "run_id" not in job:
        raise InvalidJobError("Job payload missing 'run_id'.")
    return job


def process_job(
    db: Session,
    job: dict[str, Any],
    *,
    redis_client: Any | None = None,
    clickhouse_client: Any | None = None,
) -> WorkflowRun | None:
    """Load the run referenced by a job and execute it (acquiring a lease)."""
    run_id = uuid.UUID(str(job["run_id"]))
    run = db.get(WorkflowRun, run_id)
    if run is None:
        logger.warning("run %s not found; skipping job", run_id)
        return None
    emitter = TraceEmitter.from_run(
        run, redis_client=redis_client, clickhouse_client=clickhouse_client
    )
    return execute_run(db, run, job.get("run_config"), emitter=emitter)


class Heartbeat:
    """Renews the lease and keeps the queue message from being reclaimed."""

    def __init__(
        self,
        lease: Lease,
        *,
        session_factory: Callable[[], Session],
        queue: RunQueue | None,
        msg_id: str | None,
        interval: float,
    ) -> None:
        self.lease = lease
        self._sf = session_factory
        self._queue = queue
        self._msg_id = msg_id
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="lease-heartbeat", daemon=True)
        self.beats = 0

    def start(self) -> Heartbeat:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self.tick():
                    return
            except Exception:  # noqa: BLE001 - a missed beat is retried next tick
                logger.warning("heartbeat failed for run %s", self.lease.run_id, exc_info=True)

    def tick(self) -> bool:
        """One renewal. Returns False when the heartbeat should stop."""
        if not renew_lease(self._sf, self.lease):
            if finished_under_lease(self._sf, self.lease):
                # The run ended under this lease between finish() and stop().
                logger.debug("run %s: finished; heartbeat stopping", self.lease.run_id)
                return False
            logger.warning("run %s: lease renewal refused; lease lost", self.lease.run_id)
            self.lease.lost.set()
            self.lease.halt.set()  # stop node threads at their next call
            return False
        if self._queue is not None and self._msg_id is not None:
            self._queue.touch(self._msg_id)
        self.beats += 1
        return True


_DEAD_LETTER_SQL = text(
    """
    UPDATE workflow_runs
       SET status = 'dead_lettered', termination_reason = 'dead_lettered',
           error_message = :reason, completed_at = clock_timestamp(),
           lease_owner = NULL, lease_expires_at = NULL
     WHERE id = :run_id
       AND (status = 'queued'
            OR (status = 'running'
                AND (lease_expires_at IS NULL OR lease_expires_at < clock_timestamp())))
    RETURNING 1
    """
)


_RUN_STATE_SQL = text(
    """
    SELECT status, attempt_count,
           (status = 'running' AND lease_expires_at > clock_timestamp()) AS live
      FROM workflow_runs WHERE id = :run_id
    """
)


class Worker:
    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        session_factory: Callable[[], Session] = SessionLocal,
        clickhouse_client: Any = _UNSET,
        *,
        settings: Settings | None = None,
        worker_id: str | None = None,
        stream: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.redis = redis_client or redis.Redis.from_url(
            self.settings.redis_url, decode_responses=True
        )
        self.session_factory = session_factory
        self.clickhouse = _build_clickhouse() if clickhouse_client is _UNSET else clickhouse_client
        self.worker_id = worker_id or default_worker_id()
        self.writer = _build_writer(self.settings, self.clickhouse)
        self.live: LivePublisher | None = LivePublisher(
            self.redis, live_ttl_s=self.settings.live_events_ttl_seconds)
        self.started_at = time.time()
        self._last_registry = 0.0
        self.queue = LaneQueue(
            self.redis,
            stream=stream or self.settings.run_stream_key,
            group=self.settings.run_consumer_group,
            consumer=self.worker_id,
            enabled=self.settings.run_lanes_enabled,
            long_max_wait_s=self.settings.long_lane_max_wait_seconds,
            long_slots=self.settings.long_lane_slots,
        )
        # stop_event: stop taking new messages. handoff_event: in-flight runs
        # stop at the next step boundary and hand off (set after the grace period).
        self.stop_event = threading.Event()
        self.handoff_event = threading.Event()
        self.stats: Counter[str] = Counter()
        self._stats_lock = threading.Lock()
        self._last_reclaim = 0.0
        self._last_sweep = 0.0
        # Bounded per-process run concurrency (1 = handle runs inline).
        self.max_runs = max(1, int(self.settings.worker_max_concurrent_runs))
        self._pool = (
            ThreadPoolExecutor(max_workers=self.max_runs, thread_name_prefix="run")
            if self.max_runs > 1
            else None
        )
        self._inflight: set[Future] = set()

    # --- lifecycle -------------------------------------------------------

    def install_signal_handlers(self) -> None:
        def _handler(signum: int, _frame: Any) -> None:
            logger.info(
                "worker %s: signal %s; draining for up to %.0fs",
                self.worker_id, signum, self.settings.shutdown_grace_seconds,
            )
            self.request_stop()

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)

    def request_stop(self, grace_seconds: float | None = None) -> None:
        """Stop consuming; let an in-flight run finish within the grace period,
        after which it is checkpointed and handed off at the next step boundary."""
        self.stop_event.set()
        grace = self.settings.shutdown_grace_seconds if grace_seconds is None else grace_seconds
        if grace <= 0:
            self.handoff_event.set()
        else:
            timer = threading.Timer(grace, self.handoff_event.set)
            timer.daemon = True
            timer.start()

    def run(self, *, stop_after: int | None = None, block_ms: int = 1000) -> int:
        """Consume until stopped. ``stop_after`` bounds handled messages (tests)."""
        self.queue.ensure_group()
        handled = 0
        while not self.stop_event.is_set():
            try:
                handled += self.tick(block_ms=block_ms)
            except (redis.exceptions.TimeoutError, redis.exceptions.ConnectionError) as exc:
                self._bump("redis_errors")
                logger.warning("redis unavailable (%s); backing off", exc)
                time.sleep(min(5.0, max(0.1, block_ms / 1000)))
            if stop_after is not None and handled >= stop_after:
                break
        self.drain()
        if self.live is not None:
            self.live.flush()  # not closed: run() may be called again (its thread is a daemon)
        self.writer.close()
        try:
            self.redis.delete(f"{WORKER_REGISTRY_PREFIX}{self.worker_id}")
        except Exception:  # noqa: BLE001 - best-effort deregistration
            pass
        return handled

    def _register(self) -> None:
        """Advertise liveness (TTL key) for the ops dashboard."""
        try:
            self.redis.set(
                f"{WORKER_REGISTRY_PREFIX}{self.worker_id}",
                json.dumps({
                    "worker_id": self.worker_id,
                    "started_at": self.started_at,
                    "last_seen": time.time(),
                    "max_runs": self.max_runs,
                    "active_runs": len(self._inflight) if self._pool else None,
                    "stream": self.queue.stream,
                    "stats": dict(self.stats),
                }),
                ex=self.settings.worker_registry_ttl_seconds,
            )
        except Exception:  # noqa: BLE001 - registry is informational
            logger.debug("worker registry update failed", exc_info=True)
        # What this worker can serve (models, whisper.cpp, Tesseract, PDFium),
        # refreshed at most every CAPABILITY_REFRESH_SECONDS.
        now = time.monotonic()
        if now - getattr(self, "_caps_published", -1e9) >= self.settings.capability_refresh_seconds:
            self._caps_published = now
            from worker.ai import capabilities

            capabilities.publish(self.redis, self.worker_id)

    def drain(self, timeout: float | None = None) -> None:
        """Wait for in-flight runs (concurrent mode)."""
        if self._inflight:
            wait(list(self._inflight), timeout=timeout)
            self._reap()

    def _memory_ok(self) -> bool:
        floor = self.settings.min_available_memory_mb
        if floor <= 0:
            return True
        avail = available_memory_mb()
        if avail is None or avail >= floor:
            return True
        now = time.monotonic()
        if now - getattr(self, "_last_memory_log", 0.0) > 60:
            self._last_memory_log = now
            logger.warning("not starting new runs: %d MB available, floor %d MB", avail, floor)
        metrics.MEMORY_DEFERRALS.inc()
        return False

    def _reap(self) -> None:
        for fut in [f for f in self._inflight if f.done()]:
            self._inflight.discard(fut)
            exc = fut.exception()
            if exc is not None and isinstance(exc, Exception):
                logger.error("run handler crashed", exc_info=exc)

    def _bump(self, key: str, n: int = 1) -> None:
        with self._stats_lock:
            self.stats[key] += n

    def tick(self, *, block_ms: int = 1000) -> int:
        now = time.monotonic()
        if now - self._last_registry >= 5:
            self._last_registry = now
            self._register()
        if now - self._last_sweep >= self.settings.sweep_interval_seconds:
            self._last_sweep = now
            self._sweep()
        free = 1
        if self._pool is not None:
            self._reap()
            free = self.max_runs - len(self._inflight)
            if free <= 0:
                # Back-pressure: at capacity, don't pull more work.
                wait(list(self._inflight), timeout=block_ms / 1000, return_when=FIRST_COMPLETED)
                self._reap()
                return 0
        if not self._memory_ok():
            # Phase 58: on a small host, wait instead of starting another run
            # (and its model load) while memory is short. Messages stay in the
            # stream for this or another worker.
            time.sleep(min(block_ms / 1000, 2.0))
            return 0
        messages: list[QueueMessage] = []
        if now - self._last_reclaim >= self.settings.reclaim_interval_seconds:
            self._last_reclaim = now
            messages = self.queue.reclaim(
                min_idle_ms=self.settings.visibility_timeout_ms, count=free
            )
            self._bump("reclaimed", len(messages))
        if not messages:
            messages = self.queue.read(count=free, block_ms=block_ms)
        for msg in messages:
            if self.stop_event.is_set():
                break  # leave unprocessed messages pending for other workers
            if self._pool is not None:
                self._inflight.add(self._pool.submit(self.handle, msg))
            else:
                self.handle(msg)
        return len(messages)

    def _sweep(self) -> None:
        try:
            counts = sweep(self.session_factory, self.queue, self.redis, self.settings, self.worker_id)
            for k, v in counts.items():
                self._bump(f"sweep_{k}", v)
        except Exception:  # noqa: BLE001 - sweeping is a safety net, never fatal
            logger.warning("outbox sweep failed", exc_info=True)
        if self.settings.quota_enabled:
            try:  # quota reservations abandoned by a dead worker: charge them in full
                from datetime import timedelta

                from worker.quota_ledger import settle_stale

                with session_scope(self.session_factory) as db:
                    n = settle_stale(db, older_than=timedelta(minutes=self.settings.quota_stale_reservation_minutes))
                if n:
                    self._bump("quota_reservations_settled", n)
            except Exception:  # noqa: BLE001
                logger.warning("quota sweep failed", exc_info=True)

    # --- per message -----------------------------------------------------

    def handle(self, msg: QueueMessage) -> str:
        try:
            outcome = self._handle(msg)
        except Exception:  # noqa: BLE001 - one bad message must never kill the worker
            # Audit A-DX-1: any unexpected error used to escape to main() and end
            # the process. The message stays pending; redelivery retries it and
            # repeated failures end in dead-letter (attempt-based, below).
            logger.exception("worker=%s msg=%s: unexpected error; left pending", self.worker_id, msg.id)
            outcome = "error"
        finally:
            # Frees this worker's long-lane slot whatever happened (Phase 28 lanes).
            release = getattr(self.queue, "release", None)
            if release is not None:
                release(msg.id)
        self._bump(outcome)
        metrics.QUEUE_OUTCOMES.labels(outcome).inc()
        if outcome == "dead_lettered":
            metrics.DEAD_LETTERS.inc()
        logger.info(
            "worker=%s msg=%s run=%s outcome=%s deliveries=%s reclaimed=%s",
            self.worker_id, msg.id, (msg.job or {}).get("run_id"), outcome,
            msg.deliveries, msg.reclaimed,
        )
        return outcome

    def _handle(self, msg: QueueMessage) -> str:
        if msg.job is None:
            self.queue.dead_letter(msg, f"invalid payload: {msg.parse_error}")
            return "invalid"

        try:
            run_id = uuid.UUID(str(msg.job["run_id"]))
        except ValueError:
            self.queue.dead_letter(msg, "invalid run_id")
            return "invalid"

        if msg.deliveries > self.settings.max_deliveries:
            verdict = self._over_delivered(msg, run_id)
            if verdict is not None:
                return verdict

        try:
            with session_scope(self.session_factory) as db:
                return self._execute(db, msg, run_id)
        except OperationalError:
            # Postgres unavailable: leave the message pending; it is retried by
            # this or another worker after the visibility timeout.
            logger.warning("postgres unavailable while handling run %s", run_id, exc_info=True)
            return "db_unavailable"

    def _over_delivered(self, msg: QueueMessage, run_id: uuid.UUID) -> str | None:
        """A message delivered too often. Decide by the *run*, not the message.

        Audit A-DX-3: delivery counts are per message. A duplicate (e.g. a
        sweeper re-publish) reclaimed while another worker owns the run used to
        reach the limit and dead-letter a live or recoverable run. Now:

        * run gone / finished / paused -> ack the duplicate;
        * run owned by a live lease    -> ack the duplicate (the owner holds
          its own message; the outbox sweeper covers a later owner crash);
        * run never acquired           -> the message itself cannot be
          processed: dead-letter (conditional SQL, as before);
        * otherwise (expired lease)    -> fall through and acquire; poison runs
          are dead-lettered by attempt count after acquiring (``_execute``).
        """
        with session_scope(self.session_factory) as db:
            row = db.execute(_RUN_STATE_SQL, {"run_id": run_id}).first()
        if row is None:
            self.queue.ack(msg.id)
            return "missing"
        status, attempts, live = row
        if status in TERMINAL_STATES or status == NEEDS_RECONCILIATION or live:
            self.queue.ack(msg.id)
            return "duplicate"
        if attempts == 0:
            return self._dead_letter(msg, run_id)
        return None

    def _dead_letter(self, msg: QueueMessage, run_id: uuid.UUID) -> str:
        reason = f"exceeded max deliveries ({msg.deliveries} > {self.settings.max_deliveries})"
        with session_scope(self.session_factory) as db:
            updated = db.execute(_DEAD_LETTER_SQL, {"run_id": run_id, "reason": reason}).first()
        if updated is None:
            self.queue.ack(msg.id)  # the run moved on meanwhile: just a duplicate
            return "duplicate"
        self.queue.dead_letter(msg, reason)
        return "dead_lettered"

    def _dead_letter_owned(self, msg: QueueMessage, store: RunStore, lease: Any, run: Any,
                           emitter: TraceEmitter) -> str:
        """Poison run: started more than max_deliveries times without finishing."""
        reason = (f"run started {lease.attempt} times without finishing "
                  f"(max {self.settings.max_deliveries}); dead-lettered")
        try:
            store.finish(lease, run, DEAD_LETTERED, termination_reason="dead_lettered",
                         error_message=reason, completed_at=datetime.now(timezone.utc))
        except LeaseLostError:
            return "lease_lost"
        # A terminal live event, so viewers' sockets close (audit A-TR-5).
        emitter.emit("run_failed", "failed", error_message=reason,
                     metadata={"termination_reason": "dead_lettered"})
        self.queue.dead_letter(msg, reason)
        return "dead_lettered"

    def _execute(self, db: Session, msg: QueueMessage, run_id: uuid.UUID) -> str:
        store = RunStore(db)
        lease = store.acquire(run_id, self.worker_id, self.settings.lease_ttl_seconds)
        if lease is None:
            run = store.get_run(run_id)
            if run is None:
                self.queue.ack(msg.id)
                return "missing"
            if run.status in TERMINAL_STATES or run.status == NEEDS_RECONCILIATION:
                self.queue.ack(msg.id)  # duplicate delivery of a finished run
                return "duplicate"
            return "lease_held"  # a live worker owns it; leave pending

        run = store.get_run(run_id)
        emitter = TraceEmitter.from_run(run, redis_client=self.redis, writer=self.writer,
                                        publisher=self.live)
        if lease.attempt > self.settings.max_deliveries:
            return self._dead_letter_owned(msg, store, lease, run, emitter)
        metrics.ACTIVE_RUNS.inc()
        heartbeat = Heartbeat(
            lease,
            session_factory=self.session_factory,
            queue=self.queue,
            msg_id=msg.id,
            interval=self.settings.heartbeat_interval_seconds,
        ).start()
        try:
            outcome = execute_run_under_lease(
                db,
                run,
                msg.job.get("run_config"),
                emitter,
                lease=lease,
                store=store,
                stop_event=self.handoff_event,
            )
        finally:
            heartbeat.stop()
            store.close()  # abandoned node threads can no longer use the session
            metrics.ACTIVE_RUNS.dec()

        if outcome.kind == "lease_lost":
            metrics.LEASE_LOST.inc()
        if outcome.kind == "finished":
            _observe_run(outcome.run)
            faults.hit("after_complete_before_ack")
            self.queue.ack(msg.id)
            return "recovered" if lease.is_recovery else "completed"
        if outcome.kind == "handoff":
            # Fast handoff: publish a fresh message, then ack ours.
            self.queue.publish({**msg.job, "handoff_from": self.worker_id})
            self.queue.ack(msg.id)
            return "handoff"
        if outcome.kind == "store_unavailable":
            return "db_unavailable"  # left pending; recovery resumes from checkpoints
        return outcome.kind  # lease_lost: the new owner holds its own message


def run_worker_loop(
    redis_client: redis.Redis | None = None,
    session_factory: Callable[[], Session] = SessionLocal,
    clickhouse_client: Any = _UNSET,
    *,
    stop_after: int | None = None,
    block_timeout: int = 5,
) -> int:
    """Backward-compatible entry point."""
    worker = Worker(redis_client, session_factory, clickhouse_client)
    return worker.run(stop_after=stop_after, block_ms=int(block_timeout * 1000))
