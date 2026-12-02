"""Tests for the Redis job consumer."""

import json
import threading
import time
from collections import Counter

import pytest
import redis.exceptions
from sqlalchemy.orm import Session

from worker.config import get_settings
from worker.consumer import Worker, parse_job, process_job
from worker.queue import QueueMessage
from worker.engine.errors import InvalidJobError

from .conftest import simple_graph


def test_parse_job_valid():
    raw = json.dumps({"run_id": "abc", "workflow_id": "w", "input": {}})
    job = parse_job(raw)
    assert job["run_id"] == "abc"


def test_parse_job_invalid_json():
    with pytest.raises(InvalidJobError):
        parse_job("not json{")


def test_parse_job_missing_run_id():
    with pytest.raises(InvalidJobError):
        parse_job(json.dumps({"workflow_id": "w"}))


def test_process_job_completes_run(db_session: Session, make_run):
    run = make_run(simple_graph(), input_json={"query": "go"})
    job = {
        "run_id": str(run.id),
        "workflow_id": str(run.workflow_id),
        "workflow_version_id": str(run.workflow_version_id),
        "input": {"query": "go"},
        "run_config": {},
    }
    result = process_job(db_session, job)
    assert result is not None
    assert result.status == "completed"
    assert result.output_json == {"query": "go"}


class _ScriptedQueue:
    """A RunQueue stand-in whose read() follows a script of actions."""

    def __init__(self, actions):
        self._actions = list(actions)
        self.acked: list[str] = []

    def ensure_group(self):
        pass

    def reclaim(self, **_kw):
        return []

    def read(self, **_kw):
        if not self._actions:
            return []
        action, payload = self._actions.pop(0)
        if action == "raise":
            raise payload
        return payload


def _bare_worker(queue) -> Worker:
    w = Worker.__new__(Worker)
    w.settings = get_settings().model_copy()
    w.settings.sweep_interval_seconds = 10_000
    w.settings.reclaim_interval_seconds = 10_000
    w.queue = queue
    w.stop_event = threading.Event()
    w.handoff_event = threading.Event()
    w.stats = Counter()
    from unittest.mock import MagicMock

    from worker.engine.trace_sinks import BatchingWriter

    w.writer = BatchingWriter([], flush_interval_s=0)
    w.live = None  # no live publisher: events are not streamed in these tests
    w.redis = MagicMock()
    w.worker_id = getattr(w, "worker_id", "test-worker")
    w.started_at = 0.0
    w._last_registry = time.monotonic()
    w._stats_lock = threading.Lock()
    w._pool = None
    w._inflight = set()
    w.max_runs = 1
    w._last_reclaim = w._last_sweep = time.monotonic()
    w.worker_id = "test-worker"
    return w


def _msg(job, raw=None):
    return QueueMessage(id="1-0", job=job, raw=raw or json.dumps(job))


def test_worker_dispatches_stream_message(monkeypatch):
    handled = []
    queue = _ScriptedQueue([("return", [_msg({"run_id": "r1"})])])
    w = _bare_worker(queue)
    monkeypatch.setattr(Worker, "handle", lambda self, msg: handled.append(msg.job) or "completed")
    assert w.run(stop_after=1, block_ms=0) == 1
    assert handled == [{"run_id": "r1"}]


def test_worker_dead_letters_invalid_job():
    dead = []

    class Q(_ScriptedQueue):
        def dead_letter(self, msg, reason):
            dead.append(reason)

    w = _bare_worker(Q([("return", [QueueMessage(id="1-0", job=None, raw="x", parse_error="bad")])]))
    assert w.run(stop_after=1, block_ms=0) == 1
    assert w.stats["invalid"] == 1
    assert dead and "invalid payload" in dead[0]


@pytest.mark.parametrize(
    "exc",
    [
        redis.exceptions.TimeoutError("Timeout reading from socket"),
        redis.exceptions.ConnectionError("connection refused"),
    ],
)
def test_worker_survives_redis_errors(monkeypatch, exc):
    """A Redis timeout or connection error must not crash the worker."""
    monkeypatch.setattr("worker.consumer.time.sleep", lambda _s: None)
    handled = []
    queue = _ScriptedQueue([("raise", exc), ("return", [_msg({"run_id": "r2"})])])
    w = _bare_worker(queue)
    monkeypatch.setattr(Worker, "handle", lambda self, msg: handled.append(msg.job) or "completed")
    assert w.run(stop_after=1, block_ms=0) == 1
    assert handled == [{"run_id": "r2"}]
    assert w.stats["redis_errors"] == 1


def test_stream_key_matches_api_default():
    assert get_settings().run_stream_key == "stream:workflow_runs"
