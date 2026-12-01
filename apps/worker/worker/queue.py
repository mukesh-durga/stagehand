"""Durable run queue on Redis Streams with a consumer group.

Delivery semantics: **at-least-once**. A message stays in the group's Pending
Entries List (PEL) until a worker explicitly XACKs it, which happens only after
the run reached a terminal (or reconciliation) state in Postgres. Messages held
by a crashed worker are reclaimed with XAUTOCLAIM after ``min_idle_ms``. Live
workers reset their message's idle time on every heartbeat (``touch``), so a
healthy long-running run is never reclaimed.

Duplicates (redelivery, re-dispatch by the outbox sweeper) are expected; they
are deduplicated by the run lease (see ``engine.run_store``), not by the queue.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import redis


@dataclass
class QueueMessage:
    id: str
    job: dict[str, Any] | None
    raw: str | None
    deliveries: int = 1
    reclaimed: bool = False
    parse_error: str | None = None


def _decode(msg_id: Any, fields: dict[Any, Any] | None, *, reclaimed: bool) -> QueueMessage:
    mid = msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id)
    if not fields:
        return QueueMessage(mid, None, None, reclaimed=reclaimed, parse_error="entry deleted")
    raw = fields.get("job") or fields.get(b"job")
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        job = json.loads(raw) if raw else None
    except (TypeError, ValueError) as exc:
        return QueueMessage(mid, None, raw, reclaimed=reclaimed, parse_error=str(exc))
    if not isinstance(job, dict) or "run_id" not in job:
        return QueueMessage(mid, None, raw, reclaimed=reclaimed, parse_error="missing run_id")
    return QueueMessage(mid, job, raw, reclaimed=reclaimed)


class RunQueue:
    def __init__(
        self,
        client: redis.Redis,
        *,
        stream: str,
        group: str,
        consumer: str,
    ) -> None:
        self.r = client
        self.stream = stream
        self.group = group
        self.consumer = consumer
        self.dlq = f"{stream}:dlq"

    def ensure_group(self) -> None:
        try:
            self.r.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except redis.exceptions.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(self, job: dict[str, Any]) -> str:
        return self.r.xadd(self.stream, {"job": json.dumps(job, default=str)})

    def read(self, *, count: int = 1, block_ms: int = 1000) -> list[QueueMessage]:
        resp = self.r.xreadgroup(
            self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms
        )
        out: list[QueueMessage] = []
        for _stream, entries in resp or []:
            for msg_id, fields in entries:
                out.append(_decode(msg_id, fields, reclaimed=False))
        return out

    def reclaim(self, *, min_idle_ms: int, count: int = 10) -> list[QueueMessage]:
        """Take over messages idle longer than ``min_idle_ms`` (crashed consumers)."""
        resp = self.r.xautoclaim(
            self.stream, self.group, self.consumer, min_idle_ms, start_id="0-0", count=count
        )
        claimed = resp[1] if resp else []
        deleted = resp[2] if resp and len(resp) > 2 else []
        out = [_decode(mid, fields, reclaimed=True) for mid, fields in claimed]
        for mid in deleted or []:
            out.append(_decode(mid, None, reclaimed=True))
        for m in out:
            m.deliveries = self.deliveries(m.id)
        return out

    def deliveries(self, msg_id: str) -> int:
        rows = self.r.xpending_range(self.stream, self.group, min=msg_id, max=msg_id, count=1)
        if not rows:
            return 0
        return int(rows[0].get("times_delivered", 1))

    def ack(self, msg_id: str) -> int:
        return self.r.xack(self.stream, self.group, msg_id)

    def touch(self, msg_id: str) -> None:
        """Reset the message's idle time so it is not reclaimed while we work."""
        self.r.xclaim(
            self.stream, self.group, self.consumer, 0, [msg_id], justid=True
        )

    def dead_letter(self, msg: QueueMessage, reason: str) -> str:
        dlq_id = self.r.xadd(
            self.dlq,
            {
                "job": msg.raw or "",
                "original_id": msg.id,
                "reason": reason,
                "deliveries": str(msg.deliveries),
            },
        )
        self.ack(msg.id)
        return dlq_id

    def stats(self) -> dict[str, Any]:
        info: dict[str, Any] = {"stream": self.stream, "group": self.group}
        try:
            info["length"] = self.r.xlen(self.stream)
            groups = self.r.xinfo_groups(self.stream)
            g = next((g for g in groups if _s(g.get("name")) == self.group), None)
            if g:
                info["pending"] = g.get("pending")
                info["lag"] = g.get("lag")
                info["consumers"] = g.get("consumers")
        except redis.exceptions.ResponseError:
            info["length"] = 0
        info["dead_letter_length"] = self.r.xlen(self.dlq)
        return info


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def _id_key(stream_id: str) -> tuple[int, int]:
    ms, _, seq = stream_id.partition("-")
    return int(ms), int(seq or 0)


def safe_trim(queue: RunQueue, *, dlq_max_len: int = 10_000) -> dict[str, int]:
    """Trim acknowledged history from the run stream without risking recovery.

    Everything strictly below ``min(oldest pending id, group last-delivered id)``
    has been delivered AND acknowledged, so no consumer can still need it:
    pending (unacked) entries and never-delivered entries are always kept. The
    dead-letter stream is capped (approximately) at ``dlq_max_len``.
    """
    r = queue.r
    try:
        groups = r.xinfo_groups(queue.stream)
    except redis.exceptions.ResponseError:
        return {"trimmed": 0, "dlq_trimmed": 0}
    group = next((g for g in groups if _s(g.get("name")) == queue.group), None)
    if group is None:
        return {"trimmed": 0, "dlq_trimmed": 0}
    floor = _s(group.get("last-delivered-id") or "0-0")
    pending = r.xpending(queue.stream, queue.group)
    if pending and pending.get("pending"):
        oldest = _s(pending.get("min"))
        if _id_key(oldest) < _id_key(floor):
            floor = oldest
    trimmed = 0 if floor == "0-0" else int(r.xtrim(queue.stream, minid=floor, approximate=False))
    dlq_trimmed = int(r.xtrim(queue.dlq, maxlen=dlq_max_len, approximate=True))
    return {"trimmed": trimmed, "dlq_trimmed": dlq_trimmed}
