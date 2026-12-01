"""Stream retention never removes entries still needed for delivery/recovery."""

from worker.queue import RunQueue, safe_trim


def test_trim_keeps_pending_and_undelivered(r, stream, settings):
    q = RunQueue(r, stream=stream, group=settings.run_consumer_group, consumer="c1")
    q.ensure_group()
    ids = [q.publish({"run_id": f"r{i}"}) for i in range(5)]
    q.read(count=5, block_ms=100)  # deliver all five
    for mid in ids[:3]:
        q.ack(mid)  # first three done; ids[3], ids[4] still pending (e.g. crashed worker)
    later = [q.publish({"run_id": f"late{i}"}) for i in range(2)]  # never delivered

    result = safe_trim(q)
    remaining = [mid for mid, _ in r.xrange(stream)]
    assert result["trimmed"] == 3
    assert remaining == [ids[3], ids[4], *later]
    # The pending entries are still reclaimable after trimming.
    assert {m.id for m in q.reclaim(min_idle_ms=0, count=10)} == {ids[3], ids[4]}


def test_trim_when_everything_is_acknowledged(r, stream, settings):
    q = RunQueue(r, stream=stream, group=settings.run_consumer_group, consumer="c1")
    q.ensure_group()
    ids = [q.publish({"run_id": f"r{i}"}) for i in range(4)]
    for m in q.read(count=4, block_ms=100):
        q.ack(m.id)
    safe_trim(q)
    # Everything below the last delivered id is gone; nothing undelivered existed.
    assert [mid for mid, _ in r.xrange(stream)] == [ids[-1]]


def test_trim_is_a_noop_without_a_group(r, stream, settings):
    q = RunQueue(r, stream=stream, group="missing-group", consumer="c1")
    q.publish({"run_id": "x"})
    assert safe_trim(q) == {"trimmed": 0, "dlq_trimmed": 0}
    assert r.xlen(stream) == 1
