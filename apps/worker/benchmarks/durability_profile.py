"""Where does a durable run's time go? (Phase 21)

Profiles the REAL worker path in one process (``Worker.run`` → lease →
orchestrator → checkpoints → trace sinks → ack) against the same graph run by
the bare orchestrator in memory (no lease, no checkpoints, no queue, no trace
persistence). The model is the mock provider with a fixed latency, so the gap
between the two is the cost of durability.

Instrumentation (installed before any run):
- SQL: every statement, classified by verb and table, with its time; commits;
  pool checkouts and the peak number of connections checked out at once.
- Redis: every command, including those inside pipelines.
- Durable-store calls (``RunStore`` methods, lease renewal) and trace
  emission and flushes, each with wall time.
- CPU time of the process and peak RSS.
A second, separate pass runs under cProfile to name the hot functions;
profiling distorts timing, so those numbers are not mixed with the first pass.

Usage (from apps/worker; Postgres + Redis running, ClickHouse not needed):
  .venv/bin/python benchmarks/durability_profile.py --runs 40 --latency-ms 20
  .venv/bin/python benchmarks/durability_profile.py --trace-sink postgres   # the fallback
All rows and Redis keys it creates are deleted at the end.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import os
import pstats
import re
import resource
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _configure_env(args: argparse.Namespace, stream: str) -> None:
    os.environ.update({
        "MOCK_LATENCY_MS": str(args.latency_ms),
        "MOCK_LATENCY_JITTER_MS": "0",
        "MOCK_FAILURE_RATE": "0",
        "MOCK_RATE_LIMIT_RATE": "0",
        "MOCK_SEED": "7",
        "CLICKHOUSE_ENABLED": "true" if args.trace_sink == "clickhouse" else "false",
        "TRACE_PG_FALLBACK": "true" if args.trace_sink == "postgres" else "false",
        "RUN_STREAM_KEY": stream,
        "RUN_CONSUMER_GROUP": f"{stream}:group",
        "WORKER_MAX_CONCURRENT_RUNS": str(args.slots),
        "SWEEP_INTERVAL_SECONDS": "86400",
        "RECLAIM_INTERVAL_SECONDS": "3600",
        "LEASE_TTL_SECONDS": str(args.lease_ttl),
        "HEARTBEAT_INTERVAL_SECONDS": str(args.heartbeat),
        "VISIBILITY_TIMEOUT_MS": str(int(args.lease_ttl * 2000)),
    })
    sys.path.insert(0, str(HERE.parent))
    sys.path.insert(0, str(HERE))


# --- instrumentation --------------------------------------------------------------------

_SQL_SHAPE = re.compile(r"^\s*(?:WITH\b.*?\)\s*)?(SELECT|INSERT|UPDATE|DELETE|SET|BEGIN|COMMIT|SAVEPOINT|RELEASE|ROLLBACK)"
                        r"(?:.*?\b(?:FROM|INTO|UPDATE)\s+([a-z_]+))?", re.I | re.S)


def _sql_kind(statement: str) -> str:
    m = _SQL_SHAPE.match(statement)
    if not m:
        return statement.split()[0].upper() if statement.strip() else "?"
    verb, table = m.group(1).upper(), (m.group(2) or "").lower()
    if verb == "UPDATE" and not table:
        t = re.match(r"\s*UPDATE\s+([a-z_]+)", statement, re.I)
        table = t.group(1).lower() if t else ""
    return f"{verb} {table}".strip()


class Probe:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sql: Counter[str] = Counter()
        self.sql_ms: defaultdict[str, float] = defaultdict(float)
        self.commits = 0
        self.commit_ms: list[float] = []
        self.checkouts = 0
        self.checked_out = 0
        self.peak_checked_out = 0
        self.redis: Counter[str] = Counter()  # commands, including those inside pipelines
        self.redis_round_trips = 0
        self.calls: Counter[str] = Counter()
        self.call_ms: defaultdict[str, list[float]] = defaultdict(list)
        self.enabled = False

    def timed(self, name: str, fn):  # type: ignore[no-untyped-def]
        probe = self

        def wrapper(*a, **kw):  # type: ignore[no-untyped-def]
            t0 = time.perf_counter()
            try:
                return fn(*a, **kw)
            finally:
                if probe.enabled:
                    with probe.lock:
                        probe.calls[name] += 1
                        probe.call_ms[name].append((time.perf_counter() - t0) * 1000)
        wrapper.__wrapped__ = fn  # type: ignore[attr-defined]
        return wrapper

    def install(self) -> None:
        from sqlalchemy import event

        from worker import consumer
        from worker.db import engine
        from worker.engine import run_store, trace_emitter, trace_sinks

        probe = self

        @event.listens_for(engine, "before_cursor_execute")
        def _before(conn, cursor, statement, params, context, executemany):  # type: ignore[no-untyped-def]
            conn.info.setdefault("_t0", []).append(time.perf_counter())

        @event.listens_for(engine, "after_cursor_execute")
        def _after(conn, cursor, statement, params, context, executemany):  # type: ignore[no-untyped-def]
            t0 = conn.info["_t0"].pop()
            if probe.enabled:
                kind = _sql_kind(statement)
                with probe.lock:
                    probe.sql[kind] += 1
                    probe.sql_ms[kind] += (time.perf_counter() - t0) * 1000

        original_commit = engine.dialect.do_commit

        def timed_commit(dbapi_connection):  # type: ignore[no-untyped-def]
            t0 = time.perf_counter()
            try:
                return original_commit(dbapi_connection)
            finally:
                if probe.enabled:
                    with probe.lock:
                        probe.commits += 1
                        probe.commit_ms.append((time.perf_counter() - t0) * 1000)

        engine.dialect.do_commit = timed_commit  # type: ignore[method-assign]

        @event.listens_for(engine.pool, "checkout")
        def _checkout(*_a):  # type: ignore[no-untyped-def]
            with probe.lock:
                probe.checked_out += 1
                if probe.enabled:
                    probe.checkouts += 1
                    probe.peak_checked_out = max(probe.peak_checked_out, probe.checked_out)

        @event.listens_for(engine.pool, "checkin")
        def _checkin(*_a):  # type: ignore[no-untyped-def]
            with probe.lock:
                probe.checked_out -= 1

        import redis

        original_exec = redis.Redis.execute_command
        original_pipe = redis.client.Pipeline.execute

        def exec_command(self, *args, **kw):  # type: ignore[no-untyped-def]
            if probe.enabled and args:
                with probe.lock:
                    probe.redis[str(args[0]).upper()] += 1
                    probe.redis_round_trips += 1
            return original_exec(self, *args, **kw)

        def pipe_execute(self, *a, **kw):  # type: ignore[no-untyped-def]
            if probe.enabled:
                with probe.lock:
                    probe.redis_round_trips += 1
                    for cmd in self.command_stack:
                        # redis-py keeps (args, options) tuples here (newer versions: objects)
                        cmd_args = cmd.args if hasattr(cmd, "args") else cmd[0]
                        probe.redis[str(cmd_args[0]).upper()] += 1
            return original_pipe(self, *a, **kw)

        redis.Redis.execute_command = exec_command  # type: ignore[method-assign]
        redis.client.Pipeline.execute = pipe_execute  # type: ignore[method-assign]

        for name in ("acquire", "get_run", "cancel_requested", "update_run", "save_budget", "finish",
                     "run_fenced", "save_node_progress", "load_checkpoints", "node_started",
                     "node_skipped", "node_finished"):
            setattr(run_store.RunStore, name, self.timed(f"store.{name}", getattr(run_store.RunStore, name)))
        consumer.renew_lease = self.timed("lease.renew", consumer.renew_lease)
        trace_emitter.TraceEmitter._emit_locked = self.timed(  # type: ignore[method-assign]
            "trace.emit", trace_emitter.TraceEmitter._emit_locked)
        trace_sinks.BatchingWriter.flush = self.timed(  # type: ignore[method-assign]
            "trace.flush", trace_sinks.BatchingWriter.flush)

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]
        self.enabled = False


def _cpu_s() -> float:
    return time.process_time()


def _rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024, 1)


# --- the two paths -----------------------------------------------------------------------


def durable_pass(args: argparse.Namespace, probe: Probe | None, stream: str) -> dict[str, Any]:
    import infra_bench as ib

    from worker.consumer import Worker

    sc = ib.Scenario(name="profile", group="profile", runs=args.runs, graph=args.graph,
                     latency_ms=args.latency_ms, jitter_ms=0)
    env = ib.Env(Path("/tmp"))
    wf_id, ids = ib.create_runs(sc)
    worker = Worker(worker_id=f"profile:{uuid.uuid4().hex[:6]}", stream=stream)
    worker.queue.ensure_group()
    try:
        # warm-up: one run outside the measurement (imports, pool, prepared paths)
        ib.publish(env, sc, stream, ids[:1])
        worker.run(stop_after=1, block_ms=200)
        worker.stop_event.clear()
        ib.publish(env, sc, stream, ids[1:])
        if probe is not None:
            probe.enabled = True
        cpu0, t0 = _cpu_s(), time.perf_counter()
        worker.run(stop_after=len(ids) - 1, block_ms=200)
        wall, cpu = time.perf_counter() - t0, _cpu_s() - cpu0
        if probe is not None:
            probe.enabled = False
        live = getattr(worker, "live", None)
        live_stats = ({"published": live.published, "dropped": live.dropped,
                       "failed_batches": live.failed_batches} if live is not None else None)
        statuses = Counter(ib.SessionLocal().execute(
            ib.text("SELECT status FROM workflow_runs WHERE id = ANY(:ids)"), {"ids": ids[1:]}).scalars())
        return {"runs": len(ids) - 1, "wall_s": wall, "cpu_s": cpu, "statuses": dict(statuses),
                "live": live_stats}
    finally:
        ib.cleanup(env, wf_id, ids, stream)


def memory_pass(args: argparse.Namespace) -> dict[str, Any]:
    import infra_bench as ib

    from worker.engine.budget import BudgetLedger
    from worker.engine.context import ExecutionContext
    from worker.engine.orchestrator import execute_graph
    from worker.engine.trace_emitter import TraceEmitter

    graph = ib.make_graph(args.graph)

    def one(i: int) -> None:
        emitter = TraceEmitter(f"mem-{i}", "wf", "v")
        ctx = ExecutionContext(run_id=f"mem-{i}", workflow_id="wf", workflow_version_id="v",
                               input={"query": f"run {i}"}, run_config={}, max_steps=50,
                               max_runtime_seconds=300, max_cost_usd=10.0, emitter=emitter,
                               budget=BudgetLedger())
        execute_graph(graph, ctx, emitter)

    one(-1)  # warm-up
    cpu0, t0 = _cpu_s(), time.perf_counter()
    for i in range(args.runs - 1):
        one(i)
    return {"runs": args.runs - 1, "wall_s": time.perf_counter() - t0, "cpu_s": _cpu_s() - cpu0}


# --- report -------------------------------------------------------------------------------


def _pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return round(s[min(len(s) - 1, int(p * len(s)))], 2) if s else 0.0


def report(args: argparse.Namespace, durable: dict, memory: dict, probe: Probe, hot: str) -> dict[str, Any]:
    n = durable["runs"]
    per_run = lambda x: round(x / n, 2)  # noqa: E731
    model_ms = args.latency_ms * {"linear3": 3, "fanout4": 4, "ticket": 3}[args.graph]
    out: dict[str, Any] = {
        "workload": {"graph": args.graph, "runs": n, "mock_latency_ms": args.latency_ms,
                     "model_ms_per_run": model_ms, "trace_sink": args.trace_sink,
                     "heartbeat_s": args.heartbeat, "lease_ttl_s": args.lease_ttl, "slots": args.slots},
        "durable": {"ms_per_run": round(durable["wall_s"] * 1000 / n, 1),
                    "throughput_runs_per_s": round(n / durable["wall_s"], 2),
                    "cpu_ms_per_run": round(durable["cpu_s"] * 1000 / n, 1),
                    "statuses": durable["statuses"]},
        "in_memory": {"ms_per_run": round(memory["wall_s"] * 1000 / memory["runs"], 1),
                      "cpu_ms_per_run": round(memory["cpu_s"] * 1000 / memory["runs"], 1)},
        "per_run": {
            "sql_statements": per_run(sum(probe.sql.values())),
            "sql_ms": per_run(sum(probe.sql_ms.values())),
            "commits": per_run(probe.commits),
            "commit_ms": per_run(sum(probe.commit_ms)),
            "commit_p50_ms": _pct(probe.commit_ms, 0.5),
            "pool_checkouts": per_run(probe.checkouts),
            "redis_commands": per_run(sum(probe.redis.values())),
            "redis_round_trips": per_run(probe.redis_round_trips),
        },
        "peak_connections_checked_out": probe.peak_checked_out,
        "sql_by_kind": {k: {"per_run": per_run(v), "ms_per_run": per_run(probe.sql_ms[k]),
                            "mean_ms": round(probe.sql_ms[k] / v, 3)}
                        for k, v in probe.sql.most_common()},
        "redis_by_command": {k: per_run(v) for k, v in probe.redis.most_common()},
        "calls": {k: {"per_run": per_run(v), "p50_ms": _pct(probe.call_ms[k], 0.5),
                      "p95_ms": _pct(probe.call_ms[k], 0.95),
                      "ms_per_run": per_run(sum(probe.call_ms[k]))}
                  for k, v in probe.calls.most_common()},
        "rss_mb_peak": _rss_mb(),
        "live_publisher": durable.get("live"),
        "hot_functions_cprofile": hot,
    }
    d, m = out["durable"]["ms_per_run"], out["in_memory"]["ms_per_run"]
    out["durability_overhead"] = {"ms_per_run": round(d - m, 1), "pct_of_durable": round((d - m) / d * 100, 1),
                                  "cpu_ms_per_run": round(out["durable"]["cpu_ms_per_run"]
                                                          - out["in_memory"]["cpu_ms_per_run"], 1)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=40)
    ap.add_argument("--graph", default="linear3", choices=["linear3", "fanout4", "ticket"])
    ap.add_argument("--latency-ms", type=int, default=20)
    ap.add_argument("--trace-sink", default="none", choices=["none", "postgres", "clickhouse"])
    ap.add_argument("--heartbeat", type=float, default=1.5)
    ap.add_argument("--lease-ttl", type=float, default=5.0)
    ap.add_argument("--slots", type=int, default=1, help="concurrent runs per worker process")
    ap.add_argument("--no-cprofile", action="store_true")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default=str(HERE / "results" / "durability_profile.jsonl"))
    args = ap.parse_args()
    stream = f"bench:profile:{uuid.uuid4().hex[:8]}"
    _configure_env(args, stream)

    probe = Probe()
    probe.install()
    memory = memory_pass(args)
    durable = durable_pass(args, probe, stream)
    hot = ""
    if not args.no_cprofile:
        prof = cProfile.Profile()
        stream2 = f"bench:profile:{uuid.uuid4().hex[:8]}"
        os.environ["RUN_STREAM_KEY"] = stream2
        prof.enable()
        durable_pass(args, None, stream2)
        prof.disable()
        buf = io.StringIO()
        pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(25)
        hot = buf.getvalue()
    result = report(args, durable, memory, probe, hot)
    result["label"] = args.label
    result["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "a") as f:
        f.write(json.dumps({k: v for k, v in result.items() if k != "hot_functions_cprofile"}) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "hot_functions_cprofile"}, indent=1))
    if hot:
        print(hot[:6000])


if __name__ == "__main__":
    main()
