"""Two queue lanes with bounded, starvation-free scheduling (Phase 28, audit A-SC-3).

Phase 24 measured head-of-line blocking in the single FIFO stream. Past the
mixed-workload knee, short runs waited behind long ones (short-run p99 queue
wait 36 s at 50 runs/s offered).

Runs are published to one of two durable streams:

* ``standard``: ``RUN_STREAM_KEY``;
* ``long``: ``RUN_STREAM_KEY:long``, for workflows whose recent completed runs
  took a median of at least ``LONG_RUN_THRESHOLD_SECONDS``. The API classifies
  at creation (``app/services/run_lanes.py``) and the outbox sweeper when it
  re-publishes (:func:`classify`).

:class:`LaneQueue` presents both streams through the ``RunQueue`` interface,
so the consumer, heartbeats, reclaim and dead-lettering are unchanged.
Scheduling, per free slot (short-first with aging):

* **Standard first.** A free slot takes the next standard-lane run.
* **Borrowing.** If the standard lane is empty, the slot takes a long-lane run,
  so no slot idles while either lane has work.
* **Aging, capped.** Under contention, a long-lane run is pulled ahead of the
  standard lane once the oldest waiting long run has waited
  ``LONG_LANE_MAX_WAIT_SECONDS`` (default 10), but only while this worker runs
  fewer than ``LONG_LANE_SLOTS`` long runs (default 1). Long runs therefore
  never wait unboundedly behind a standard backlog, and they never take more
  than that many slots per worker away from short runs.
* **Blocking.** When both lanes are empty, the worker blocks on both streams
  at once, so pickup latency is unchanged for either lane.

The first design (weighted round-robin, 3:1) was measured and replaced. Long
runs were 5% of arrivals but received 25% of pulls, and each one held its slot
far longer than a short run. Under saturation that is close to strict
priority for the longest jobs: throughput fell by about 30% and short-run p99
queue wait rose (docs/scalability.md, "Queue lanes").

The age of the oldest long run comes from its stream id (the publish time, in
Redis server time). A re-published run counts from its re-publication.

Message ids from the long lane are prefixed with ``long:`` so ``ack``,
``touch``, ``deliveries`` and ``dead_letter`` reach the right stream; ids of
the two streams can otherwise collide. Standard-lane ids are unchanged.

With ``RUN_LANES_ENABLED=false`` only the standard stream exists and is read:
this is exactly the pre-Phase-28 single FIFO, kept as the baseline for the
A/B in docs/scalability.md.

A message read by the multi-stream blocking call may come with a second one
from the other lane. It is kept in this worker's PEL and returned by the next
``read`` (at most one per lane). Until then it is idle like any undelivered
pending entry, and other workers may reclaim it after the visibility timeout.
The run lease deduplicates either way.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import redis
from sqlalchemy import text
from sqlalchemy.orm import Session

from worker.queue import QueueMessage, RunQueue, _decode

STANDARD, LONG = "standard", "long"
LONG_PREFIX = "long:"

_MEDIAN_SQL = text(
    """
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (completed_at - started_at)))
      FROM (SELECT started_at, completed_at FROM workflow_runs
             WHERE workflow_id = :wf AND status = 'completed'
               AND started_at IS NOT NULL AND completed_at IS NOT NULL
             ORDER BY created_at DESC LIMIT 20) recent
    """
)


def classify(db: Session, workflow_id: Any, threshold_s: float, enabled: bool = True) -> str:
    """The lane for a workflow's next run, from its recent completed runs."""
    if not enabled:
        return STANDARD
    try:
        wf = uuid.UUID(str(workflow_id))
    except ValueError:
        return STANDARD
    median = db.execute(_MEDIAN_SQL, {"wf": wf}).scalar()
    return LONG if median is not None and float(median) >= threshold_s else STANDARD


class LaneQueue:
    """``RunQueue``-compatible view of the standard and long lanes."""

    def __init__(self, client: redis.Redis, *, stream: str, group: str, consumer: str,
                 enabled: bool = True, long_max_wait_s: float = 10.0, long_slots: int = 1) -> None:
        self.r = client
        self.group = group
        self.consumer = consumer
        self.standard = RunQueue(client, stream=stream, group=group, consumer=consumer)
        self.long = RunQueue(client, stream=f"{stream}:long", group=group, consumer=consumer) if enabled else None
        self.long_max_wait_ms = max(0.0, float(long_max_wait_s)) * 1000.0
        self.long_slots = max(1, int(long_slots))
        self._held: set[str] = set()  # long-lane messages this worker holds (read, not yet released)
        self._held_lock = threading.Lock()  # released from executor threads
        self._next_age_check = 0.0  # monotonic; the oldest long run cannot be due before this
        self._stash: list[QueueMessage] = []

    # The consumer, sweeper and tests use these RunQueue attributes.
    @property
    def stream(self) -> str:
        return self.standard.stream

    @property
    def dlq(self) -> str:
        return self.standard.dlq

    def lanes(self) -> list[RunQueue]:
        return [self.standard] + ([self.long] if self.long is not None else [])

    # --- routing --------------------------------------------------------------------------

    def _route(self, msg_id: str) -> tuple[RunQueue, str]:
        if msg_id.startswith(LONG_PREFIX):
            if self.long is None:
                raise ValueError(f"long-lane message {msg_id} but lanes are disabled")
            return self.long, msg_id[len(LONG_PREFIX):]
        return self.standard, msg_id

    def _tag(self, msgs: list[QueueMessage], lane: RunQueue) -> list[QueueMessage]:
        if lane is self.long:
            for m in msgs:
                m.id = LONG_PREFIX + m.id
            with self._held_lock:
                self._held.update(m.id for m in msgs)
        return msgs

    def release(self, msg_id: str) -> None:
        """The consumer finished with a message (whatever the outcome): frees a long slot."""
        if msg_id.startswith(LONG_PREFIX):
            with self._held_lock:
                self._held.discard(msg_id)

    def long_in_flight(self) -> int:
        with self._held_lock:
            return len(self._held)

    def ensure_group(self) -> None:
        for q in self.lanes():
            q.ensure_group()

    def publish(self, job: dict[str, Any]) -> str:
        if job.get("lane") == LONG and self.long is not None:
            return LONG_PREFIX + self.long.publish(job)
        return self.standard.publish(job)

    def ack(self, msg_id: str) -> int:
        q, raw = self._route(msg_id)
        self.release(msg_id)
        return q.ack(raw)

    def touch(self, msg_id: str) -> None:
        q, raw = self._route(msg_id)
        q.touch(raw)

    def deliveries(self, msg_id: str) -> int:
        q, raw = self._route(msg_id)
        return q.deliveries(raw)

    def dead_letter(self, msg: QueueMessage, reason: str) -> str:
        q, raw = self._route(msg.id)
        tagged, msg.id = msg.id, raw
        self.release(tagged)
        try:
            return q.dead_letter(msg, reason)
        finally:
            msg.id = tagged

    # --- scheduling -----------------------------------------------------------------------

    def _long_due(self) -> bool:
        """Aging: is the oldest waiting long run past its bound, with a long slot free?"""
        assert self.long is not None
        if self.long_in_flight() >= self.long_slots:
            return False
        now = time.monotonic()
        if now < self._next_age_check:
            return False
        head_ms = self._oldest_undelivered_ms(self.long)
        if head_ms is None:
            # Anything published from now on needs the full bound anyway.
            self._next_age_check = now + self.long_max_wait_ms / 1000.0
            return False
        secs, micros = self.r.time()
        age_ms = secs * 1000.0 + micros / 1000.0 - head_ms
        if age_ms >= self.long_max_wait_ms:
            return True
        self._next_age_check = now + (self.long_max_wait_ms - age_ms) / 1000.0
        return False

    def _oldest_undelivered_ms(self, lane: RunQueue) -> float | None:
        """Publish time (ms) of the next entry the group has not delivered yet."""
        groups = self.r.xinfo_groups(lane.stream)
        last = next((g["last-delivered-id"] for g in groups
                     if (g["name"].decode() if isinstance(g["name"], bytes) else g["name"]) == self.group), None)
        if last is None:
            return None
        last = last.decode() if isinstance(last, bytes) else str(last)
        head = self.r.xrange(lane.stream, min=f"({last}", max="+", count=1)
        if not head:
            return None
        hid = head[0][0]
        hid = hid.decode() if isinstance(hid, bytes) else str(hid)
        return float(hid.split("-", 1)[0])

    def _pull(self, lane: RunQueue) -> list[QueueMessage]:
        return self._tag(lane.read(count=1, block_ms=None), lane)  # type: ignore[arg-type]

    def read(self, *, count: int = 1, block_ms: int = 1000) -> list[QueueMessage]:
        if self.long is None:
            return self.standard.read(count=count, block_ms=block_ms)
        out: list[QueueMessage] = []
        while self._stash and len(out) < count:
            out.append(self._stash.pop(0))
        # One slot at a time, so the long-slot cap holds whatever ``count`` is.
        while len(out) < count:
            got = self._pull(self.long) if self._long_due() else []
            if not got:
                got = self._pull(self.standard)
            if not got:
                got = self._pull(self.long)  # standard lane empty: borrow
            if not got:
                break
            out.extend(got)
        if out:
            return out
        return self._blocking_read(block_ms)

    def _blocking_read(self, block_ms: int) -> list[QueueMessage]:
        assert self.long is not None
        resp = self.r.xreadgroup(self.group, self.consumer,
                                 {self.standard.stream: ">", self.long.stream: ">"}, count=1, block=block_ms)
        got: list[QueueMessage] = []
        for stream, entries in resp or []:
            name = stream.decode() if isinstance(stream, bytes) else str(stream)
            lane = self.long if name == self.long.stream else self.standard
            got.extend(self._tag([_decode(i, f, reclaimed=False) for i, f in entries], lane))
        if len(got) > 1:  # one per stream at most: keep the extra for the next read
            self._stash.extend(got[1:])
            got = got[:1]
        return got

    def reclaim(self, *, min_idle_ms: int, count: int = 10) -> list[QueueMessage]:
        out = self.standard.reclaim(min_idle_ms=min_idle_ms, count=count)
        if self.long is not None and len(out) < count:
            out += self._tag(self.long.reclaim(min_idle_ms=min_idle_ms, count=count - len(out)), self.long)
        return out

    def stats(self) -> dict[str, Any]:
        info = self.standard.stats()
        if self.long is not None:
            info["lanes"] = {STANDARD: dict(info), LONG: {**self.long.stats(), "held_here": self.long_in_flight()}}
        return info
