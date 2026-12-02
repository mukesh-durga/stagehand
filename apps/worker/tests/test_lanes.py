"""Phase 28 (A-SC-3): two queue lanes, short-first with aging and a long-slot cap."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator

import pytest
import redis

from worker.config import get_settings
from worker.lanes import LONG, LONG_PREFIX, LaneQueue


@pytest.fixture
def r() -> redis.Redis:
    client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis not available")
    return client


@pytest.fixture
def key(r: redis.Redis) -> Iterator[str]:
    k = f"test:lanes:{uuid.uuid4().hex[:10]}"
    yield k
    r.delete(k, f"{k}:dlq", f"{k}:long", f"{k}:long:dlq")


def _q(r: redis.Redis, key: str, **kw) -> LaneQueue:  # type: ignore[no-untyped-def]
    q = LaneQueue(r, stream=key, group="g", consumer="c1", **kw)
    q.ensure_group()
    return q


def _job(lane: str, i: int) -> dict:
    return {"run_id": str(uuid.uuid4()), "lane": lane, "i": i}


def test_publish_routes_by_lane_and_ids_route_back(r: redis.Redis, key: str) -> None:
    q = _q(r, key)
    q.publish(_job("standard", 0))
    q.publish(_job(LONG, 0))
    assert r.xlen(key) == 1 and r.xlen(f"{key}:long") == 1
    msgs = q.read(count=2, block_ms=100)
    assert sorted(m.job["lane"] for m in msgs) == ["long", "standard"]
    long_msg = next(m for m in msgs if m.job["lane"] == LONG)
    assert long_msg.id.startswith(LONG_PREFIX)
    assert q.deliveries(long_msg.id) == 1
    q.touch(long_msg.id)
    for m in msgs:
        assert q.ack(m.id) == 1  # each ack reached its own stream
    assert r.xpending(key, "g")["pending"] == 0 and r.xpending(f"{key}:long", "g")["pending"] == 0


def _backlog(q: LaneQueue, standard: int, long: int) -> None:
    for i in range(standard):
        q.publish(_job("standard", i))
    for i in range(long):
        q.publish(_job(LONG, i))


def test_standard_lane_first_while_long_runs_are_young(r: redis.Redis, key: str) -> None:
    """Both lanes backlogged, long runs under the aging bound: short work goes first."""
    q = _q(r, key, long_max_wait_s=60)
    _backlog(q, standard=6, long=3)
    assert [m.job["lane"] for m in q.read(count=6, block_ms=100)] == ["standard"] * 6
    # Standard lane drained: free slots borrow from the long lane (work-conserving).
    assert [m.job["lane"] for m in q.read(count=3, block_ms=100)] == [LONG] * 3


def test_an_aged_long_run_jumps_the_backlog_within_the_slot_cap(r: redis.Redis, key: str) -> None:
    """Aging gives long runs a bounded wait; the cap keeps them to N slots per worker."""
    q = _q(r, key, long_max_wait_s=0.2, long_slots=1)
    _backlog(q, standard=0, long=3)
    time.sleep(0.3)  # the long runs are now past the bound
    _backlog(q, standard=100, long=0)
    first = [m for m in q.read(count=4, block_ms=100)]
    assert [m.job["lane"] for m in first] == [LONG, "standard", "standard", "standard"]
    assert q.long_in_flight() == 1
    # The slot cap holds across reads while the long run is in flight ...
    assert [m.job["lane"] for m in q.read(count=4, block_ms=100)] == ["standard"] * 4
    # ... and releasing it (the consumer does this when handle() returns) frees the slot.
    q.release(first[0].id)
    assert q.long_in_flight() == 0
    assert q.read(count=1, block_ms=100)[0].job["lane"] == LONG


def test_ack_and_dead_letter_free_the_long_slot(r: redis.Redis, key: str) -> None:
    q = _q(r, key, long_max_wait_s=0)
    _backlog(q, standard=0, long=2)
    a, b = q.read(count=2, block_ms=100)
    assert q.long_in_flight() == 2  # borrowed: the standard lane was empty
    q.ack(a.id)
    q.dead_letter(b, "test")
    assert q.long_in_flight() == 0


def test_long_runs_are_not_starved_by_a_continuous_standard_backlog(r: redis.Redis, key: str) -> None:
    """Simulated worker with 4 slots and a standard lane that never empties."""
    q = _q(r, key, long_max_wait_s=0.15, long_slots=1)
    _backlog(q, standard=400, long=5)
    served_long, held = 0, []
    deadline = time.monotonic() + 5
    while served_long < 5 and time.monotonic() < deadline:
        for m in q.read(count=4 - len(held), block_ms=50):
            held.append(m)
            served_long += m.job["lane"] == LONG
        time.sleep(0.05)  # every slot finishes its run ...
        for m in held:
            q.ack(m.id)  # ... and is acked (which also releases a long slot)
        held = []
        _backlog(q, standard=8, long=0)  # standard arrivals keep coming
    assert served_long == 5


def test_blocking_read_wakes_for_either_lane(r: redis.Redis, key: str) -> None:
    q = _q(r, key)

    def later() -> None:
        time.sleep(0.2)
        LaneQueue(r, stream=key, group="g", consumer="producer").publish(_job(LONG, 0))

    threading.Thread(target=later).start()
    start = time.monotonic()
    got = q.read(count=1, block_ms=3000)
    assert [m.job["lane"] for m in got] == [LONG]
    assert time.monotonic() - start < 2.0  # woke on the long stream, not after the timeout


def test_disabled_lanes_read_only_the_standard_stream(r: redis.Redis, key: str) -> None:
    q = _q(r, key, enabled=False)
    q.publish(_job(LONG, 0))  # no long lane: published to the standard stream
    assert r.xlen(key) == 1 and not r.exists(f"{key}:long")
    assert [m.id.startswith(LONG_PREFIX) for m in q.read(count=1, block_ms=100)] == [False]


def test_dead_letter_and_reclaim_use_the_message_lane(r: redis.Redis, key: str) -> None:
    q = _q(r, key)
    q.publish(_job(LONG, 0))
    [msg] = q.read(count=1, block_ms=100)
    other = LaneQueue(r, stream=key, group="g", consumer="c2")
    [taken] = other.reclaim(min_idle_ms=0, count=5)
    assert taken.id == msg.id and taken.reclaimed and taken.deliveries == 2
    other.dead_letter(taken, "test")
    assert taken.id.startswith(LONG_PREFIX)  # the caller's id is left as it was
    assert r.xlen(f"{key}:long:dlq") == 1 and r.xlen(f"{key}:dlq") == 0
    assert r.xpending(f"{key}:long", "g")["pending"] == 0
