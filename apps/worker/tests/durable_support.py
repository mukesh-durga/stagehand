"""Shared helpers + fixtures for durable-execution integration tests.

Real local Redis and Postgres; rows are committed and cleaned up per test.
"""

from __future__ import annotations

import threading
import uuid
from collections import Counter
from typing import Any

import pytest
import redis
from sqlalchemy import delete, select, text

from worker import faults
from worker.ai.providers.mock_provider import MockModelProvider
from worker.config import get_settings
from worker.consumer import Worker
from worker.db import SessionLocal
from worker.dispatcher import SWEEP_LOCK_KEY
from worker.engine.nodes import agent_node
from worker.faults import InjectedCrash
from worker.models import NodeExecution, Workflow, WorkflowRun, WorkflowVersion



@pytest.fixture
def r() -> redis.Redis:
    client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis not available")
    return client


@pytest.fixture
def stream(r: redis.Redis):
    key = f"test:stream:{uuid.uuid4().hex[:10]}"
    yield key
    r.delete(key, f"{key}:dlq", SWEEP_LOCK_KEY)


@pytest.fixture
def settings():
    s = get_settings().model_copy()
    s.lease_ttl_seconds = 2.0
    s.heartbeat_interval_seconds = 0.3
    s.visibility_timeout_ms = 0  # reclaim immediately in tests
    s.reclaim_interval_seconds = 0.0
    s.sweep_interval_seconds = 10_000.0  # sweeper only when called explicitly
    s.max_deliveries = 5
    s.dispatch_grace_seconds = 0.0
    s.redispatch_after_seconds = 0.0
    s.orphan_grace_seconds = 0.0
    return s


@pytest.fixture
def calls(monkeypatch):
    """Count real provider calls per node (the expensive, at-least-once part)."""
    counter: Counter[str] = Counter()
    lock = threading.Lock()

    class CountingProvider(MockModelProvider):
        def __init__(self, delay_ms: int = 0) -> None:
            super().__init__(delay_ms=delay_ms)

        def generate(self, *, model, messages, temperature=0.2, max_tokens=512):
            node = messages[0]["content"]  # prompt carries the node id (see _graph)
            with lock:
                counter[node] += 1
            return super().generate(
                model=model, messages=messages, temperature=temperature, max_tokens=max_tokens
            )

    state = {"delay": 0}
    monkeypatch.setattr(
        agent_node, "get_provider", lambda settings=None: CountingProvider(state["delay"])
    )
    counter.state = state  # type: ignore[attr-defined]
    return counter


@pytest.fixture
def created():
    ids: list[uuid.UUID] = []
    yield ids
    with SessionLocal() as db:
        if ids:
            db.execute(delete(Workflow).where(Workflow.id.in_(ids)))
            db.commit()


def _graph(n_agents: int = 3) -> dict[str, Any]:
    nodes = [{"id": "in", "type": "input", "config": {}}]
    edges = []
    prev = "in"
    for i in range(n_agents):
        nid = f"a{i}"
        nodes.append({"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid}})
        edges.append({"id": f"e{i}", "source": prev, "target": nid})
        prev = nid
    nodes.append({"id": "out", "type": "output", "config": {}})
    edges.append({"id": "eo", "source": prev, "target": "out"})
    return {"nodes": nodes, "edges": edges}


def _make_run(created, graph=None, *, status="queued", **fields) -> uuid.UUID:
    with SessionLocal() as db:
        wf = Workflow(name="durable-test")
        db.add(wf)
        db.flush()
        v = WorkflowVersion(workflow_id=wf.id, version_number=1, graph_json=graph or _graph())
        db.add(v)
        db.flush()
        wf.current_version_id = v.id
        run = WorkflowRun(
            workflow_id=wf.id,
            workflow_version_id=v.id,
            status=status,
            input_json={"query": "go"},
            run_config_json={"max_cost_usd": 1.0},
            **fields,
        )
        db.add(run)
        db.commit()
        created.append(wf.id)
        return run.id


def _job(run_id: uuid.UUID) -> dict[str, Any]:
    return {"run_id": str(run_id), "run_config": {}}


def _worker(r, stream, settings, name: str) -> Worker:
    w = Worker(r, SessionLocal, None, settings=settings, worker_id=name, stream=stream)
    w.queue.ensure_group()
    return w


def _run(run_id: uuid.UUID) -> WorkflowRun:
    with SessionLocal() as db:
        return db.get(WorkflowRun, run_id)


def _nodes(run_id: uuid.UUID) -> dict[str, NodeExecution]:
    with SessionLocal() as db:
        rows = db.scalars(select(NodeExecution).where(NodeExecution.run_id == run_id)).all()
        return {n.node_id: n for n in rows}


def _pending(r, stream, settings) -> int:
    return r.xpending(stream, settings.run_consumer_group)["pending"]


def _expire_lease(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        db.execute(
            text("UPDATE workflow_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = :id"),
            {"id": run_id},
        )
        db.commit()


def _crash(worker: Worker, point: str, *, skip: int = 0) -> None:
    faults.arm(point, skip=skip)
    try:
        with pytest.raises(InjectedCrash):
            worker.tick(block_ms=200)
    finally:
        faults.disarm_all()


def _recover(r, stream, settings, run_id) -> Worker:
    """A second worker takes over after the crashed owner's lease expires."""
    _expire_lease(run_id)
    w2 = _worker(r, stream, settings, "worker-B")
    w2.tick(block_ms=200)
    return w2


