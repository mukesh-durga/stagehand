"""Parallel execution combined with durability and worker-level concurrency."""

from __future__ import annotations

import time
from collections import Counter

from .durable_support import _crash, _job, _make_run, _nodes, _recover, _run, _worker


def _diamond() -> dict:
    agent = lambda nid: {"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid}}  # noqa: E731
    return {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            agent("a0"), agent("a1"), agent("a2"),
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [
            {"id": "1", "source": "in", "target": "a0"},
            {"id": "2", "source": "in", "target": "a1"},
            {"id": "3", "source": "a0", "target": "a2"},
            {"id": "4", "source": "a1", "target": "a2"},
            {"id": "5", "source": "a2", "target": "out"},
        ],
    }


def test_crash_mid_parallel_branch_reuses_completed_sibling(r, stream, settings, created, calls):
    run_id = _make_run(created, _diamond())
    w1 = _worker(r, stream, settings, "worker-A")
    w1.queue.publish(_job(run_id))
    # Checkpoints: in(0), then the first finished branch(1) -> crash.
    _crash(w1, "after_checkpoint", skip=1)
    done_before = {k for k, v in _nodes(run_id).items() if v.status == "completed"}
    # Pure input/output steps are recomputed, not checkpointed; one branch is.
    assert "in" not in _nodes(run_id) and len(done_before) == 1

    _recover(r, stream, settings, run_id)
    assert _run(run_id).status == "completed"
    # The branch checkpointed before the crash was not re-executed.
    first_branch = done_before.pop()
    assert calls[first_branch] == 1
    assert calls["a2"] == 1


def test_worker_runs_multiple_runs_concurrently(r, stream, settings, created, calls):
    """worker_max_concurrent_runs=3: three 400 ms runs overlap in one process."""
    calls.state["delay"] = 400  # type: ignore[attr-defined]
    graph = {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            {"id": "a0", "type": "agent", "config": {"modelPolicy": "cheap", "prompt": "a0"}},
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [{"id": "1", "source": "in", "target": "a0"}, {"id": "2", "source": "a0", "target": "out"}],
    }
    settings.worker_max_concurrent_runs = 3
    run_ids = [_make_run(created, graph) for _ in range(3)]
    w = _worker(r, stream, settings, "worker-A")
    for rid in run_ids:
        w.queue.publish(_job(rid))
    start = time.monotonic()
    w.tick(block_ms=200)
    w.drain(timeout=10)
    elapsed = time.monotonic() - start
    assert all(_run(rid).status == "completed" for rid in run_ids)
    assert elapsed < 1.0  # sequential would take >= 1.2 s
    assert Counter(w.stats)["completed"] == 3
