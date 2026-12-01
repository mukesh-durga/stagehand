"""Trace persistence (batched sinks), metrics derivation, worker registry."""

from __future__ import annotations

import json
import time
import uuid

from prometheus_client import REGISTRY
from sqlalchemy import text

from worker import metrics
from worker.db import SessionLocal, engine
from worker.engine.trace_emitter import TraceEmitter
from worker.engine.trace_sinks import BatchingWriter, PostgresSink

from .durable_support import _make_run, _worker


class ListSink:
    name = "list"

    def __init__(self) -> None:
        self.batches: list[list] = []

    def write(self, events) -> None:
        self.batches.append(list(events))


class BrokenSink:
    name = "broken"

    def write(self, events) -> None:
        raise RuntimeError("store down")


def test_batching_flushes_on_size_and_terminal_events():
    sink = ListSink()
    w = BatchingWriter([sink], max_batch=3, flush_interval_s=0)
    em = TraceEmitter("r", "w", "v", writer=w)
    em.emit_run_started()
    em.emit_node_started("a")
    assert sink.batches == []  # buffered
    em.emit_node_completed("a", 5)  # batch full
    assert [len(b) for b in sink.batches] == [3]
    em.emit_run_completed(10)  # terminal -> immediate
    assert [len(b) for b in sink.batches] == [3, 1]


def test_interval_flush_and_close():
    sink = ListSink()
    w = BatchingWriter([sink], max_batch=1000, flush_interval_s=0.05)
    TraceEmitter("r", "w", "v", writer=w).emit_node_started("a")
    time.sleep(0.2)
    assert sum(len(b) for b in sink.batches) == 1
    w.close()


def test_failing_sink_never_breaks_emission_or_other_sinks():
    good = ListSink()
    w = BatchingWriter([BrokenSink(), good], max_batch=1, flush_interval_s=0)
    em = TraceEmitter("r", "w", "v", writer=w)
    em.emit_run_started()
    assert len(good.batches) == 1 and w.failed_batches == 1


def test_postgres_sink_is_idempotent(created):
    run_id = _make_run(created)
    with SessionLocal() as db:
        wf, ver = db.execute(text("SELECT workflow_id, workflow_version_id FROM workflow_runs WHERE id=:i"),
                             {"i": run_id}).one()
    em = TraceEmitter(run_id, wf, ver)
    event = em.emit_run_started()
    sink = PostgresSink(engine)
    sink.write([event])
    sink.write([event])  # retried flush
    with SessionLocal() as db:
        n = db.execute(text("SELECT count(*) FROM trace_events_pg WHERE run_id=:i"), {"i": run_id}).scalar()
        db.execute(text("DELETE FROM trace_events_pg WHERE run_id=:i"), {"i": run_id})
        db.commit()
    assert n == 1


def test_worker_without_clickhouse_persists_traces_to_postgres(r, stream, settings, created, calls):
    """The gap found in Phase 6: without ClickHouse, the API saw no worker events."""
    run_id = _make_run(created)
    w = _worker(r, stream, settings, "worker-A")
    assert [s.name for s in w.writer.sinks] == ["postgres"]
    w.queue.publish({"run_id": str(run_id), "run_config": {}})
    w.tick(block_ms=200)
    w.writer.flush()
    with SessionLocal() as db:
        types = db.execute(text("SELECT event_type FROM trace_events_pg WHERE run_id=:i"),
                           {"i": run_id}).scalars().all()
        db.execute(text("DELETE FROM trace_events_pg WHERE run_id=:i"), {"i": run_id})
        db.commit()
    assert "run_started" in types and "run_completed" in types and "model_completed" in types


def _value(name: str, labels: dict | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def test_metrics_are_derived_from_trace_events():
    before = _value("stagehand_model_calls_total", {"provider": "ollama", "outcome": "success"})
    before_reuse = _value("stagehand_checkpoint_reused_total")
    em = TraceEmitter("r", "w", "v")
    em.emit_model_completed("a", "qwen2.5:3b", input_tokens=10, output_tokens=5, latency_ms=300)
    em.emit_checkpoint_reused("b", attempt=1, worker_id="w")
    assert _value("stagehand_model_calls_total", {"provider": "ollama", "outcome": "success"}) == before + 1
    assert _value("stagehand_checkpoint_reused_total") == before_reuse + 1
    # No per-run labels anywhere (bounded cardinality).
    for family in REGISTRY.collect():
        if family.name.startswith("stagehand_"):
            for sample in family.samples:
                assert not {"run_id", "user_id", "invocation_id"} & set(sample.labels)


def test_worker_registers_liveness(r, stream, settings):
    w = _worker(r, stream, settings, f"worker-{uuid.uuid4().hex[:6]}")
    w._register()
    key = f"stagehand:workers:{w.worker_id}"
    data = json.loads(r.get(key))
    assert data["worker_id"] == w.worker_id and 0 < r.ttl(key) <= settings.worker_registry_ttl_seconds
    r.delete(key)
    assert metrics.ACTIVE_RUNS is not None
