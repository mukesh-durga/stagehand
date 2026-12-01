"""Infrastructure benchmarks against REAL worker processes.

Workload: the MOCK model provider with a seeded latency distribution
(``MOCK_LATENCY_MS`` ± ``MOCK_LATENCY_JITTER_MS``). No LLM is called; these
numbers measure the orchestration runtime (queueing, leases, checkpoints,
scheduling, recovery), not model quality or provider speed.

Each scenario:
  1. creates synthetic workflow runs directly in Postgres (status queued),
  2. publishes their jobs (Redis Stream for the current engine; the legacy
     BLPOP list for the pre-upgrade baseline),
  3. starts N real worker subprocesses (``python -m worker.main``),
  4. optionally injects faults (SIGKILL a worker, STAGEHAND_FAULTS exit points,
     duplicate deliveries, `docker pause` of Redis/Postgres),
  5. waits for terminal states and computes metrics from DB timestamps,
  6. deletes every synthetic row and Redis key it created.

Usage (from apps/worker):
  .venv/bin/python benchmarks/infra_bench.py --profile smoke
  .venv/bin/python benchmarks/infra_bench.py --profile full --out benchmarks/results
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
WORKER_ROOT = HERE.parent
REPO_ROOT = WORKER_ROOT.parents[1]
sys.path.insert(0, str(WORKER_ROOT))

import redis  # noqa: E402
from sqlalchemy import text  # noqa: E402

from worker.config import get_settings  # noqa: E402
from worker.db import SessionLocal  # noqa: E402

LEGACY_SHA = "591f9d1"
LEGACY_QUEUE = "queue:workflow_runs"


# --- workloads ------------------------------------------------------------------


def _agent(nid: str, **cfg: Any) -> dict[str, Any]:
    return {"id": nid, "type": "agent", "config": {"modelPolicy": "cheap", "prompt": nid, **cfg}}


def make_graph(kind: str, *, max_retries: int = 2) -> dict[str, Any]:
    if kind == "linear3":
        ids = ["a0", "a1", "a2"]
        nodes = [{"id": "in", "type": "input", "config": {}}]
        nodes += [_agent(i, maxRetries=max_retries) for i in ids]
        nodes.append({"id": "out", "type": "output", "config": {}})
        chain = ["in", *ids, "out"]
        edges = [{"id": f"e{i}", "source": a, "target": b} for i, (a, b) in enumerate(zip(chain, chain[1:]))]
        return {"nodes": nodes, "edges": edges}
    if kind == "fanout4":
        nodes = [{"id": "in", "type": "input", "config": {}}]
        edges = []
        for i in range(4):
            nodes.append(_agent(f"b{i}", maxRetries=max_retries))
            edges += [
                {"id": f"i{i}", "source": "in", "target": f"b{i}"},
                {"id": f"o{i}", "source": f"b{i}", "target": "out"},
            ]
        nodes.append({"id": "out", "type": "output", "config": {}})
        return {"nodes": nodes, "edges": edges}
    if kind == "ticket":
        # in -> a0 -> ticket (side effect) -> a1 -> a2 -> out
        nodes = [
            {"id": "in", "type": "input", "config": {}},
            _agent("a0", maxRetries=max_retries),
            {"id": "ticket", "type": "tool", "config": {
                "toolName": "mock_create_ticket", "title": "Bench {{query}}", "severity": "low"}},
            _agent("a1", maxRetries=max_retries),
            _agent("a2", maxRetries=max_retries),
            {"id": "out", "type": "output", "config": {}},
        ]
        chain = ["in", "a0", "ticket", "a1", "a2", "out"]
        edges = [{"id": f"e{i}", "source": a, "target": b} for i, (a, b) in enumerate(zip(chain, chain[1:]))]
        return {"nodes": nodes, "edges": edges}
    raise ValueError(kind)


@dataclass
class Scenario:
    name: str
    group: str
    engine: str = "current"  # current | legacy
    workers: int = 1
    worker_runs: int = 1  # WORKER_MAX_CONCURRENT_RUNS
    run_concurrency: int = 1  # per-run parallel branches
    runs: int = 24
    graph: str = "linear3"
    latency_ms: int = 100
    jitter_ms: int = 30
    failure_rate: float = 0.0
    rate_limit_rate: float = 0.0
    max_retries: int = 2
    duplicate_jobs: int = 1  # publish each job this many times
    kill_at_s: float | None = None  # SIGKILL one worker after this delay
    worker_faults: str = ""  # STAGEHAND_FAULTS for worker #0
    pause_container: str | None = None  # docker pause target
    pause_at_s: float = 1.0
    pause_for_s: float = 3.0
    clickhouse: bool = False
    # Postgres trace sink when ClickHouse is off (Phase 9). Off by default so
    # results stay comparable with the Phase 5 baseline; measured separately.
    trace_pg: bool = False
    lease_ttl_s: float = 5.0
    heartbeat_s: float = 1.5
    visibility_ms: int = 6000
    timeout_s: float = 180.0
    reps: int = 1
    notes: str = ""


# --- infrastructure helpers ---------------------------------------------------------


class Env:
    def __init__(self, workdir: Path) -> None:
        self.settings = get_settings()
        self.r = redis.Redis.from_url(self.settings.redis_url, decode_responses=True)
        self.workdir = workdir
        self.db_url = self.settings.effective_database_url
        self.legacy_root: Path | None = None

    def legacy(self) -> Path:
        if self.legacy_root is None:
            target = self.workdir / f"legacy-{LEGACY_SHA}"
            if not (target / "apps/worker/worker").exists():
                target.mkdir(parents=True, exist_ok=True)
                archive = subprocess.run(
                    ["git", "-C", str(REPO_ROOT), "archive", LEGACY_SHA, "apps/worker"],
                    check=True, capture_output=True,
                ).stdout
                subprocess.run(["tar", "-x", "-C", str(target)], input=archive, check=True)
            self.legacy_root = target / "apps/worker"
        return self.legacy_root


def create_runs(sc: Scenario) -> tuple[uuid.UUID, list[uuid.UUID]]:
    graph = make_graph(sc.graph, max_retries=sc.max_retries)
    # Well-formed builder graphs carry canvas positions (the API serializes them).
    for i, node in enumerate(graph["nodes"]):
        node.setdefault("position", {"x": i * 160, "y": 0})
    rc = {
        "max_steps": 50, "max_runtime_seconds": 300, "max_cost_usd": 10.0,
        "max_tokens": None, "max_concurrency": sc.run_concurrency,
    }
    with SessionLocal() as db:
        wf_id = uuid.uuid4()
        v_id = uuid.uuid4()
        db.execute(text("INSERT INTO workflows (id, name) VALUES (:id, :n)"),
                   {"id": wf_id, "n": f"bench:{sc.name}"})
        db.execute(
            text("INSERT INTO workflow_versions (id, workflow_id, version_number, graph_json) "
                 "VALUES (:id, :wf, 1, CAST(:g AS jsonb))"),
            {"id": v_id, "wf": wf_id, "g": json.dumps(graph)},
        )
        db.execute(text("UPDATE workflows SET current_version_id = :v WHERE id = :wf"), {"v": v_id, "wf": wf_id})
        ids = [uuid.uuid4() for _ in range(sc.runs)]
        for i, rid in enumerate(ids):
            db.execute(
                text("INSERT INTO workflow_runs (id, workflow_id, workflow_version_id, status, input_json, "
                     "run_config_json, dispatched_at) VALUES (:id, :wf, :v, 'queued', CAST(:inp AS jsonb), "
                     "CAST(:rc AS jsonb), clock_timestamp())"),
                {"id": rid, "wf": wf_id, "v": v_id,
                 "inp": json.dumps({"query": f"run {i}"}), "rc": json.dumps(rc)},
            )
        db.commit()
    return wf_id, ids


def publish(env: Env, sc: Scenario, stream: str, ids: list[uuid.UUID]) -> None:
    pipe = env.r.pipeline()
    for _ in range(sc.duplicate_jobs):
        for rid in ids:
            job = {"run_id": str(rid), "run_config": {}}
            if sc.engine == "legacy":
                pipe.rpush(LEGACY_QUEUE, json.dumps(job))
            else:
                pipe.xadd(stream, {"job": json.dumps(job)})
    pipe.execute()


def worker_env(env: Env, sc: Scenario, stream: str, index: int) -> dict[str, str]:
    e = dict(os.environ)
    e.update({
        "DATABASE_URL": env.db_url,
        "REDIS_URL": env.settings.redis_url,
        "RUN_STREAM_KEY": stream,
        "RUN_CONSUMER_GROUP": f"{stream}:group",
        "WORKER_MAX_CONCURRENT_RUNS": str(sc.worker_runs),
        "CLICKHOUSE_ENABLED": "true" if sc.clickhouse else "false",
        "TRACE_PG_FALLBACK": "true" if sc.trace_pg else "false",
        "MOCK_LATENCY_MS": str(sc.latency_ms),
        "MOCK_LATENCY_JITTER_MS": str(sc.jitter_ms),
        "MOCK_FAILURE_RATE": str(sc.failure_rate),
        "MOCK_RATE_LIMIT_RATE": str(sc.rate_limit_rate),
        "MOCK_SEED": "7",
        "LEASE_TTL_SECONDS": str(sc.lease_ttl_s),
        "HEARTBEAT_INTERVAL_SECONDS": str(sc.heartbeat_s),
        "VISIBILITY_TIMEOUT_MS": str(sc.visibility_ms),
        "RECLAIM_INTERVAL_SECONDS": "1",
        # The outbox sweeper scans the whole DB; keep it out of benchmark streams.
        "SWEEP_INTERVAL_SECONDS": "86400",
        "SHUTDOWN_GRACE_SECONDS": "2",
        "PYTHONUNBUFFERED": "1",
    })
    if index == 0 and sc.worker_faults:
        e["STAGEHAND_FAULTS"] = sc.worker_faults
    else:
        e.pop("STAGEHAND_FAULTS", None)
    return e


def start_workers(env: Env, sc: Scenario, stream: str, logdir: Path) -> list[subprocess.Popen]:
    procs = []
    for i in range(sc.workers):
        log = open(logdir / f"{sc.name}-w{i}.log", "w")  # noqa: SIM115 - closed with process
        if sc.engine == "legacy":
            cmd = [sys.executable, str(HERE / "legacy_worker.py"), str(env.legacy())]
        else:
            cmd = [sys.executable, "-m", "worker.main"]
        procs.append(subprocess.Popen(
            cmd, cwd=str(WORKER_ROOT), env=worker_env(env, sc, stream, i),
            stdout=log, stderr=subprocess.STDOUT,
        ))
    return procs


def stop_workers(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
    deadline = time.monotonic() + 10
    for p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            p.kill()


class ResourceSampler(threading.Thread):
    """Samples CPU% and RSS of worker processes with `ps` every 0.5 s."""

    def __init__(self, pids: list[int]) -> None:
        super().__init__(daemon=True)
        self.pids = pids
        self.samples: list[tuple[float, float]] = []  # (total cpu %, total rss MB)
        self._stop_evt = threading.Event()

    def run(self) -> None:
        while not self._stop_evt.wait(0.5):
            try:
                out = subprocess.run(
                    ["ps", "-o", "%cpu=,rss=", "-p", ",".join(map(str, self.pids))],
                    capture_output=True, text=True, timeout=2,
                ).stdout
            except Exception:  # noqa: BLE001
                continue
            cpu = rss = 0.0
            for line in out.strip().splitlines():
                parts = line.split()
                if len(parts) == 2:
                    cpu += float(parts[0])
                    rss += float(parts[1]) / 1024
            if out.strip():
                self.samples.append((cpu, rss))

    def stop(self) -> dict[str, float | None]:
        self._stop_evt.set()
        if not self.samples:
            return {"cpu_pct_mean": None, "cpu_pct_peak": None, "rss_mb_peak": None}
        cpus = [c for c, _ in self.samples]
        return {
            "cpu_pct_mean": round(statistics.mean(cpus), 1),
            "cpu_pct_peak": round(max(cpus), 1),
            "rss_mb_peak": round(max(r for _, r in self.samples), 1),
        }


def wait_terminal(ids: list[uuid.UUID], timeout_s: float) -> float:
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        with SessionLocal() as db:
            n = db.execute(
                text("SELECT count(*) FROM workflow_runs WHERE id = ANY(:ids) "
                     "AND status IN ('completed','failed','cancelled','dead_lettered','needs_reconciliation')"),
                {"ids": ids},
            ).scalar()
        if n == len(ids):
            break
        time.sleep(0.25)
    return time.monotonic() - start


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 1)


def collect(env: Env, ids: list[uuid.UUID], kill_time: datetime | None) -> dict[str, Any]:
    with SessionLocal() as db:
        runs = db.execute(
            text("SELECT id, status, attempt_count, created_at, started_at, completed_at "
                 "FROM workflow_runs WHERE id = ANY(:ids)"), {"ids": ids},
        ).all()
        nodes = db.execute(
            text("SELECT run_id, node_type, attempt_count, attempts_json FROM node_executions "
                 "WHERE run_id = ANY(:ids)"), {"ids": ids},
        ).all()
        tickets = db.execute(
            text("SELECT run_id, count(*) FROM mock_tickets WHERE run_id = ANY(:ids) GROUP BY run_id"),
            {"ids": ids},
        ).all()
    completed = [r for r in runs if r.status == "completed"]
    e2e = [(r.completed_at - r.created_at).total_seconds() * 1000 for r in completed]
    qwait = [(r.started_at - r.created_at).total_seconds() * 1000 for r in runs if r.started_at]
    if completed:
        t0 = min(r.created_at for r in runs)
        t1 = max(r.completed_at for r in completed)
        wall = max((t1 - t0).total_seconds(), 1e-9)
        busy = sum((r.completed_at - r.started_at).total_seconds() for r in completed if r.started_at)
    else:
        wall, busy = None, 0.0
    retries = 0
    for rid in ids:
        try:
            raw = env.r.lrange(f"run:{rid}:events", 0, -1)
        except Exception:  # noqa: BLE001
            raw = []
        retries += sum(1 for x in raw if '"retry_scheduled"' in x)
    # Recovery latency: kill -> first step started by the new owner, per run.
    first_resume: dict[Any, float] = {}
    if kill_time is not None:
        for n in nodes:
            for a in n.attempts_json or []:
                if a.get("run_attempt", 1) >= 2 and a.get("started_at"):
                    started = datetime.fromisoformat(a["started_at"])
                    if started > kill_time:
                        ms = (started - kill_time).total_seconds() * 1000
                        first_resume[n.run_id] = min(ms, first_resume.get(n.run_id, ms))
    recovery_ms = list(first_resume.values())
    node_attempts = [n.attempt_count for n in nodes]
    dup_tickets = sum(max(0, c - 1) for _, c in tickets)
    return {
        "runs": len(ids),
        "completed": len(completed),
        "completion_rate": round(len(completed) / len(ids), 4) if ids else None,
        "status_counts": _counts(r.status for r in runs),
        "throughput_runs_per_s": round(len(completed) / wall, 3) if wall else None,
        "nodes_per_s": round(sum(1 for _ in nodes) / wall, 2) if wall and nodes else None,
        "e2e_ms": {"p50": pct(e2e, .5), "p95": pct(e2e, .95), "p99": pct(e2e, .99),
                   "mean": round(statistics.mean(e2e), 1) if e2e else None},
        "queue_wait_ms": {"p50": pct(qwait, .5), "p95": pct(qwait, .95), "p99": pct(qwait, .99)},
        "wall_s": round(wall, 3) if wall else None,
        "busy_run_seconds": round(busy, 3),
        "recovered_runs": sum(1 for r in runs if (r.attempt_count or 0) > 1),
        "node_reexecutions": sum(max(0, a - 1) for a in node_attempts),
        "retry_events": retries,
        "tickets_total": sum(c for _, c in tickets),
        "duplicate_side_effects": dup_tickets,
        "recovery_latency_ms": {"min": pct(recovery_ms, 0), "p50": pct(recovery_ms, .5),
                                "max": pct(recovery_ms, 1)} if recovery_ms else None,
    }


def _counts(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def cleanup(env: Env, wf_id: uuid.UUID, ids: list[uuid.UUID], stream: str) -> None:
    with SessionLocal() as db:
        db.execute(text("DELETE FROM mock_tickets WHERE run_id = ANY(:ids)"), {"ids": ids})
        db.execute(text("DELETE FROM usage_events WHERE run_id = ANY(:ids)"), {"ids": ids})
        db.execute(text("DELETE FROM workflows WHERE id = :id"), {"id": wf_id})  # cascades
        db.commit()
    keys = [f"run:{rid}:events" for rid in ids] + [stream, f"{stream}:dlq"]
    for i in range(0, len(keys), 500):
        env.r.delete(*keys[i:i + 500])
    env.r.delete(LEGACY_QUEUE)


def run_once(env: Env, sc: Scenario, logdir: Path) -> dict[str, Any]:
    stream = f"bench:stream:{uuid.uuid4().hex[:8]}"
    procs: list[subprocess.Popen] = []
    kill_time: datetime | None = None
    killed_pid = None
    paused = False
    wf_id: uuid.UUID | None = None
    ids: list[uuid.UUID] = []
    try:
        procs = start_workers(env, sc, stream, logdir)
        time.sleep(1.5)  # interpreter + import + group creation
        sampler = ResourceSampler([p.pid for p in procs])
        sampler.start()
        # Runs are created immediately before publishing, so created_at marks
        # the moment work became available (queue wait excludes worker startup).
        wf_id, ids = create_runs(sc)
        publish(env, sc, stream, ids)
        published = time.monotonic()
        if sc.kill_at_s is not None:
            time.sleep(sc.kill_at_s)
            victim = procs[0]
            kill_time = datetime.now(timezone.utc)
            victim.send_signal(signal.SIGKILL)
            killed_pid = victim.pid
        if sc.pause_container:
            time.sleep(max(0.0, sc.pause_at_s - (time.monotonic() - published)))
            subprocess.run(["docker", "pause", sc.pause_container], check=True, capture_output=True)
            paused = True
            time.sleep(sc.pause_for_s)
            subprocess.run(["docker", "unpause", sc.pause_container], check=True, capture_output=True)
            paused = False
        waited = wait_terminal(ids, sc.timeout_s)
        resources = sampler.stop()
        metrics = collect(env, ids, kill_time)
        metrics.update(resources)
        metrics["harness_wait_s"] = round(waited, 2)
        metrics["timed_out"] = metrics["completed"] < len(ids) and waited >= sc.timeout_s
        if killed_pid:
            metrics["killed_worker_pid"] = killed_pid
        exit_codes = [p.poll() for p in procs]
        metrics["fault_exit_codes"] = [c for c in exit_codes if c not in (None, 0)]
        total_slots = sc.workers * sc.worker_runs
        if metrics["wall_s"]:
            metrics["worker_utilization"] = round(metrics["busy_run_seconds"] / (metrics["wall_s"] * total_slots), 3)
        return metrics
    finally:
        if paused and sc.pause_container:
            subprocess.run(["docker", "unpause", sc.pause_container], capture_output=True)
        stop_workers(procs)
        if wf_id is not None:
            cleanup(env, wf_id, ids, stream)


def aggregate(reps: list[dict[str, Any]]) -> dict[str, Any]:
    def series(key: str, sub: str | None = None) -> list[float]:
        out = []
        for r in reps:
            v = r.get(key)
            if sub is not None and isinstance(v, dict):
                v = v.get(sub)
            if isinstance(v, (int, float)):
                out.append(float(v))
        return out

    def stat(vals: list[float]) -> dict[str, float | None]:
        if not vals:
            return {"mean": None, "stdev": None, "n": 0}
        return {"mean": round(statistics.mean(vals), 3),
                "stdev": round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0, "n": len(vals)}

    return {
        "throughput_runs_per_s": stat(series("throughput_runs_per_s")),
        "e2e_p50_ms": stat(series("e2e_ms", "p50")),
        "e2e_p95_ms": stat(series("e2e_ms", "p95")),
        "e2e_p99_ms": stat(series("e2e_ms", "p99")),
        "queue_wait_p95_ms": stat(series("queue_wait_ms", "p95")),
        "completion_rate": stat(series("completion_rate")),
        "cpu_pct_mean": stat(series("cpu_pct_mean")),
        "rss_mb_peak": stat(series("rss_mb_peak")),
    }


# --- scenario profiles ---------------------------------------------------------------


def scenarios(profile: str) -> list[Scenario]:
    if profile == "smoke":
        return [
            Scenario("smoke-1w", "smoke", workers=1, runs=6, latency_ms=20, jitter_ms=5),
            Scenario("smoke-kill", "smoke", workers=2, runs=8, graph="ticket", latency_ms=150,
                     jitter_ms=0, kill_at_s=0.6, timeout_s=60),
        ]
    base = dict(runs=48, graph="linear3", latency_ms=100, jitter_ms=30, reps=3)
    out: list[Scenario] = []
    for n in (1, 2, 4, 8):
        out.append(Scenario(f"scale-{n}w", "scaling", workers=n, **base))
    out.append(Scenario("slots-1w4r", "scaling", workers=1, worker_runs=4, **base,
                        notes="1 process, 4 concurrent runs (threads)"))
    for n in (1, 4):
        out.append(Scenario(f"legacy-{n}w", "baseline", engine="legacy", workers=n, **base,
                            notes=f"pre-upgrade worker @ {LEGACY_SHA}"))
        out.append(Scenario(f"current-{n}w", "baseline", workers=n, **base))
    for c in (1, 4):
        out.append(Scenario(f"fanout-c{c}", "parallel", workers=1, run_concurrency=c, runs=24,
                            graph="fanout4", latency_ms=150, jitter_ms=30, reps=3))
    out.append(Scenario("burst-100", "burst", workers=8, worker_runs=4, runs=100, graph="linear3",
                        latency_ms=100, jitter_ms=30, reps=2))
    out.append(Scenario("clickhouse-on", "tracing", workers=2, clickhouse=True, **base))
    out.append(Scenario("clickhouse-off", "tracing", workers=2, clickhouse=False, **base))
    out.append(Scenario("postgres-traces", "tracing", workers=2, trace_pg=True, **base,
                        notes="ClickHouse off, batched Postgres trace sink on"))
    fault = dict(runs=40, latency_ms=150, jitter_ms=30, reps=3, timeout_s=120)
    out.append(Scenario("kill-current", "faults", workers=4, graph="ticket", kill_at_s=2.0, **fault))
    out.append(Scenario("kill-legacy", "faults", engine="legacy", workers=4, graph="linear3",
                        kill_at_s=2.0, **{**fault, "timeout_s": 45},
                        notes="legacy has no ticket tool; same agent chain"))
    out.append(Scenario("exit-after-effect", "faults", workers=2, graph="ticket",
                        worker_faults="after_node_execute:exit@5", **fault,
                        notes="worker 0 exits right after a step (often the ticket) returned"))
    out.append(Scenario("duplicates-x3", "faults", workers=2, duplicate_jobs=3, graph="ticket",
                        runs=30, latency_ms=50, jitter_ms=10, reps=3))
    out.append(Scenario("flaky-provider", "faults", workers=2, failure_rate=0.10, rate_limit_rate=0.05,
                        max_retries=4, runs=40, latency_ms=100, jitter_ms=30, reps=3))
    # `docker pause` of shared infrastructure is opt-in (--include-container-pauses):
    # during the first full run, a postgres pause coincided with the container
    # VM (Colima) restarting, which also stopped unrelated containers.
    out.append(Scenario("redis-pause-3s", "infra-pause", workers=2, pause_container="stagehand-redis",
                        runs=30, latency_ms=100, jitter_ms=30, reps=2, timeout_s=90))
    out.append(Scenario("postgres-pause-3s", "infra-pause", workers=2, pause_container="stagehand-postgres",
                        runs=30, latency_ms=100, jitter_ms=30, reps=2, timeout_s=90))
    return out


def environment_info() -> dict[str, Any]:
    def cmd(args: list[str]) -> str:
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""

    sha = cmd(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"])
    dirty = bool(cmd(["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--", "apps"]))
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "git_sha": sha,
        "git_dirty_apps": dirty,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu": cmd(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
        "cpu_cores": os.cpu_count(),
        "memory_gb": round(int(cmd(["sysctl", "-n", "hw.memsize"]) or 0) / 1e9, 1) or None,
        "redis": cmd(["docker", "exec", "stagehand-redis", "redis-server", "--version"]),
        "postgres": cmd(["docker", "exec", "stagehand-postgres", "postgres", "--version"]),
        "workload": "mock provider, seeded latency (MOCK_SEED=7); no LLM calls",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=["smoke", "full"], default="smoke")
    ap.add_argument("--only", nargs="*", help="scenario names or groups to run")
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--workdir", default=None, help="scratch dir (legacy checkout, logs)")
    ap.add_argument("--include-container-pauses", action="store_true",
                    help="also run `docker pause` scenarios (affects the shared container VM)")
    args = ap.parse_args()

    workdir = Path(args.workdir or tempfile.mkdtemp(prefix="stagehand-bench-"))
    logdir = workdir / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    env = Env(workdir)
    env.r.ping()

    selected = [s for s in scenarios(args.profile)
                if (not args.only or s.name in args.only or s.group in args.only)
                and (s.group != "infra-pause" or args.include_container_pauses)]
    report: dict[str, Any] = {"environment": environment_info(), "profile": args.profile, "scenarios": []}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"infra-{args.profile}-{stamp}.json"
    for sc in selected:
        reps = []
        for i in range(sc.reps):
            print(f"[{sc.name}] rep {i + 1}/{sc.reps} …", flush=True)
            try:
                m = run_once(env, replace(sc), logdir)
            except Exception as exc:  # noqa: BLE001 - record and continue
                print(f"   ERROR: {type(exc).__name__}: {exc}", flush=True)
                reps.append({"error": f"{type(exc).__name__}: {exc}"})
                continue
            print(f"   completed {m['completed']}/{m['runs']}  thr={m['throughput_runs_per_s']}/s  "
                  f"p95={m['e2e_ms']['p95']}ms  recovered={m['recovered_runs']}  "
                  f"dup_effects={m['duplicate_side_effects']}", flush=True)
            reps.append(m)
        ok = [r for r in reps if "error" not in r]
        report["scenarios"].append(
            {"scenario": asdict(sc), "repetitions": reps, "summary": aggregate(ok) if ok else None}
        )
        # Written after every scenario so an interruption loses at most one.
        path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"wrote {path}\nworker logs: {logdir}")


if __name__ == "__main__":
    main()
