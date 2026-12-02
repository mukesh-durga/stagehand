"""Sustained-load and reliability experiments (Phase 24).

Unlike ``infra_bench.py`` (a fixed batch inserted straight into Postgres), runs
here *arrive over time* through the real API: an open-loop Poisson process
POSTs ``/workflows/{id}/run``, so admission control, the transactional outbox,
the Redis stream, leases and the trace pipeline are all on the path. A 1 Hz
sampler records queue depth, database and Redis state, and process resources.

Isolation (nothing shared with the developer's stack or other projects):
  Postgres  a throwaway native cluster (initdb) on 127.0.0.1:5499 by default,
            database ``stagehand_load``, recreated per experiment. The Colima
            VM that hosts the project containers has 2 vCPUs shared with other
            projects; load stays off it. ``--pg-url`` uses another server.
  Redis     logical DB 12 of Stagehand's Redis (flushed per experiment; the
            script refuses any other index). Redis work is light here.
  API       127.0.0.1:8013 (one uvicorn process).
  Workers   N real ``python -m worker.main`` processes, mock inference.

Usage (from apps/worker):
  .venv/bin/python benchmarks/soak.py --list
  .venv/bin/python benchmarks/soak.py --experiment saturation --out benchmarks/results/phase24
  .venv/bin/python benchmarks/soak.py --experiment smoke         # 1-minute self-check

Numbers describe this laptop under these settings. They are not production
capacity.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import redis
import sqlalchemy as sa

HERE = Path(__file__).resolve().parent
WORKER_ROOT = HERE.parent
REPO = WORKER_ROOT.parents[1]
API_ROOT = REPO / "apps" / "api"
API_PY = str(API_ROOT / ".venv" / "bin" / "python") if (API_ROOT / ".venv").exists() else "python"
STREAM = "stream:workflow_runs"
GROUP = "stagehand-workers"
LOAD_DB = "stagehand_load"
REDIS_DB = 12


# --- workloads ------------------------------------------------------------------------------


def _agent(nid: str, **cfg: Any) -> dict[str, Any]:
    return {"id": nid, "type": "agent", "position": {"x": 0, "y": 0},
            "config": {"label": nid, "prompt": nid, "modelPolicy": "cheap", "maxRetries": 1, **cfg}}


def _io(nid: str, kind: str) -> dict[str, Any]:
    return {"id": nid, "type": kind, "position": {"x": 0, "y": 0}, "config": {"label": nid}}


def _chain(ids: list[str]) -> list[dict[str, Any]]:
    return [{"id": f"{a}-{b}", "source": a, "target": b} for a, b in zip(ids, ids[1:])]


def graph(kind: str) -> dict[str, Any]:
    """Workflow classes. Mock latency comes from the worker env (MOCK_LATENCY_MS)."""
    if kind == "short":  # 1 model call
        return {"nodes": [_io("in", "input"), _agent("a"), _io("out", "output")], "edges": _chain(["in", "a", "out"])}
    if kind == "long":  # ~6 s of slow, abortable calls
        nodes = [_io("in", "input"), _agent("slow1", mockDelayMs=4000), _agent("slow2", mockDelayMs=2000),
                 _io("out", "output")]
        return {"nodes": nodes, "edges": _chain(["in", "slow1", "slow2", "out"])}
    if kind == "large":  # 12 sequential steps
        ids = [f"s{i}" for i in range(12)]
        return {"nodes": [_io("in", "input"), *[_agent(i) for i in ids], _io("out", "output")],
                "edges": _chain(["in", *ids, "out"])}
    if kind == "parallel":  # 6 parallel agents, then a join
        branches = [f"p{i}" for i in range(6)]
        nodes = [_io("in", "input"), *[_agent(b) for b in branches], _agent("join"), _io("out", "output")]
        edges = [{"id": f"in-{b}", "source": "in", "target": b} for b in branches]
        edges += [{"id": f"{b}-join", "source": b, "target": "join"} for b in branches]
        edges += [{"id": "join-out", "source": "join", "target": "out"}]
        return {"nodes": nodes, "edges": edges}
    if kind == "side_effect":  # a transactional external effect between two steps
        nodes = [_io("in", "input"), _agent("prep"),
                 {"id": "ticket", "type": "tool", "position": {"x": 0, "y": 0},
                  "config": {"label": "ticket", "toolName": "mock_create_ticket", "title": "Load {{query}}",
                             "severity": "low"}},
                 _agent("after"), _io("out", "output")]
        return {"nodes": nodes, "edges": _chain(["in", "prep", "ticket", "after", "out"])}
    if kind == "storm":  # the provider stalls past the timeout: retry, then fallback
        nodes = [_io("in", "input"),
                 _agent("flaky", mockDelayMs=1500, timeoutMs=400, maxRetries=1, fallbackModel="strong"),
                 _io("out", "output")]
        return {"nodes": nodes, "edges": _chain(["in", "flaky", "out"])}
    raise ValueError(kind)


RUN_CONFIG = {"parallel": {"max_concurrency": 6}}


@dataclass
class Step:
    seconds: float
    rate: float  # arrivals per second (Poisson)


@dataclass
class Experiment:
    name: str
    steps: list[Step]
    mix: dict[str, float]
    workers: int = 4
    worker_slots: int = 4  # WORKER_MAX_CONCURRENT_RUNS
    mock_latency_ms: int = 50
    mock_jitter_ms: int = 20
    kill_every_s: float | None = None  # SIGKILL a random worker this often...
    restart_after_s: float = 3.0  # ...and start a replacement this much later
    duplicate_frac: float = 0.0  # re-publish this share of jobs (duplicate delivery)
    cancel_frac: float = 0.0  # cancel this share of runs shortly after submission
    storm: tuple[float, float] | None = None  # [start, end) s: all arrivals hit a stalling provider
    max_inflight: int = 100_000
    max_active_per_workflow: int = 100_000
    drain_timeout_s: float = 180.0
    lease_ttl_s: float = 6.0
    notes: str = ""


MIXED = {"short": 0.5, "large": 0.15, "parallel": 0.15, "side_effect": 0.15, "long": 0.05}

EXPERIMENTS: dict[str, Experiment] = {
    "smoke": Experiment("smoke", [Step(30, 2.0)], MIXED, workers=2, worker_slots=2, kill_every_s=12,
                        duplicate_frac=0.1, cancel_frac=0.05, storm=(10, 18), drain_timeout_s=90,
                        notes="1-minute harness self-check"),
    "saturation": Experiment(
        "saturation", [Step(45, r) for r in (2, 4, 6, 8, 11, 14, 18)], {"short": 1.0},
        notes="step the arrival rate of short runs until throughput stops tracking it"),
    "saturation_mixed": Experiment(
        "saturation_mixed", [Step(45, r) for r in (1, 2, 3, 4, 5, 6)], MIXED,
        notes="same, mixed sizes and durations"),
    "sustained": Experiment(
        "sustained", [Step(600, 0.0)], MIXED,  # rate filled in from --rate
        notes="10 minutes of mixed traffic below the measured knee"),
    "faults": Experiment(
        "faults", [Step(300, 0.0)], MIXED, kill_every_s=30, duplicate_frac=0.1, cancel_frac=0.05,
        storm=(120, 180), notes="repeated worker kills, duplicate delivery, cancellations, a provider stall window"),
    "backpressure": Experiment(
        "backpressure", [Step(60, 0.0), Step(90, 0.0), Step(60, 0.0)], {"short": 0.7, "long": 0.3},
        max_inflight=60, notes="offered load 0.5x, 2x, 0.5x capacity with an admission limit of 60 in-flight runs"),
    "parallel": Experiment(
        "parallel", [Step(180, 0.0)], {"parallel": 1.0}, notes="fan-out/fan-in agent runs only"),
}


# --- isolated infrastructure ------------------------------------------------------------------


class Infra:
    def __init__(self, args: argparse.Namespace, logdir: Path) -> None:
        self.args = args
        self.logdir = logdir
        self.pg_port = args.pg_port
        self.pg_dir = Path(args.pg_dir)
        self.pg_url = args.pg_url or f"postgresql+psycopg2://stagehand@127.0.0.1:{self.pg_port}/{LOAD_DB}"
        self.native = not args.pg_url
        self.redis_url = f"{args.redis_base.rstrip('/')}/{REDIS_DB}"
        self.api_port = args.api_port
        self.api: subprocess.Popen | None = None
        self.workers: dict[int, subprocess.Popen] = {}
        self.worker_index: dict[int, int] = {}  # pid -> slot index
        self.r = redis.Redis.from_url(self.redis_url, decode_responses=True)

    # Postgres
    def pg_admin_url(self) -> str:
        return self.pg_url.rsplit("/", 1)[0] + "/postgres"

    def start_pg(self) -> None:
        if not self.native:
            return
        if not (self.pg_dir / "PG_VERSION").exists():
            self.pg_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["initdb", "-D", str(self.pg_dir), "-U", "stagehand", "--auth=trust", "-E", "UTF8"],
                           check=True, capture_output=True)
        if subprocess.run(["pg_ctl", "-D", str(self.pg_dir), "status"], capture_output=True).returncode == 0:
            return  # already running (e.g. --keep-pg from a previous experiment)
        opts = (f"-p {self.pg_port} -c unix_socket_directories='' -c listen_addresses=127.0.0.1 "
                "-c max_connections=300 -c shared_buffers=256MB")
        subprocess.run(["pg_ctl", "-D", str(self.pg_dir), "-l", str(self.logdir / "postgres.log"), "-w", "-o", opts,
                        "start"], check=True, capture_output=True)

    def stop_pg(self) -> None:
        if self.native:
            subprocess.run(["pg_ctl", "-D", str(self.pg_dir), "-m", "fast", "stop"], capture_output=True)
            if not self.args.keep_pg:
                shutil.rmtree(self.pg_dir, ignore_errors=True)

    def postmaster_pid(self) -> int | None:
        try:
            return int((self.pg_dir / "postmaster.pid").read_text().split()[0]) if self.native else None
        except (OSError, ValueError):
            return None

    def reset(self) -> None:
        """Fresh database and Redis DB for an experiment."""
        assert LOAD_DB.endswith("_load")
        eng = sa.create_engine(self.pg_admin_url(), isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            c.execute(sa.text(f'DROP DATABASE IF EXISTS "{LOAD_DB}" WITH (FORCE)'))
            c.execute(sa.text(f'CREATE DATABASE "{LOAD_DB}"'))
        eng.dispose()
        assert self.redis_url.endswith(f"/{REDIS_DB}")
        self.r.flushdb()
        subprocess.run([API_PY, "-m", "alembic", "upgrade", "head"], cwd=API_ROOT, env=self.env({}), check=True,
                       capture_output=True)

    def env(self, extra: dict[str, str]) -> dict[str, str]:
        e = dict(os.environ)
        e.update({
            "DATABASE_URL": self.pg_url, "REDIS_URL": self.redis_url, "APP_ENV": "development",
            "TRACE_STORAGE": "postgres", "CLICKHOUSE_ENABLED": "false", "MODEL_PROVIDER": "mock",
            "CHEAP_MODEL_NAME": "", "STRONG_MODEL_NAME": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JWT_SECRET_KEY": "load-test-only-secret-not-used-anywhere-else-0123",
            "AUTH_RATE_LIMIT_PER_MINUTE": "100000", "RUN_RATE_LIMIT_PER_MINUTE": "1000000",
            "STAGEHAND_FAULTS": "", "PYTHONUNBUFFERED": "1",
        })
        e.update(extra)
        return e

    # API
    def start_api(self, exp: Experiment) -> None:
        log = open(self.logdir / f"{exp.name}-api.log", "w")  # noqa: SIM115 - closed with the process
        self.api = subprocess.Popen(
            [API_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.api_port),
             "--log-level", "warning", "--workers", str(self.args.api_workers)],
            cwd=API_ROOT, env=self.env({"MAX_INFLIGHT_RUNS": str(exp.max_inflight),
                                        "MAX_ACTIVE_RUNS_PER_WORKFLOW": str(exp.max_active_per_workflow),
                                        "MAX_ACTIVE_RUNS_PER_USER": str(exp.max_inflight)}),
            stdout=log, stderr=subprocess.STDOUT)
        wait_for(lambda: _http("GET", f"{self.api_base}/health")[0] == 200, 60, "API")

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    # Workers
    def worker_env(self, exp: Experiment) -> dict[str, str]:
        hb = max(0.5, exp.lease_ttl_s / 4)
        return self.env({
            "WORKER_MAX_CONCURRENT_RUNS": str(exp.worker_slots),
            "MOCK_LATENCY_MS": str(exp.mock_latency_ms), "MOCK_LATENCY_JITTER_MS": str(exp.mock_jitter_ms),
            "MOCK_SEED": "7", "LEASE_TTL_SECONDS": str(exp.lease_ttl_s), "HEARTBEAT_INTERVAL_SECONDS": str(hb),
            "VISIBILITY_TIMEOUT_MS": str(int(exp.lease_ttl_s * 1000)), "RECLAIM_INTERVAL_SECONDS": "1",
            "SHUTDOWN_GRACE_SECONDS": "2",
        })

    def start_worker(self, slot: int, exp: Experiment) -> subprocess.Popen:
        log = open(self.logdir / f"{exp.name}-w{slot}.log", "a")  # noqa: SIM115
        p = subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER_ROOT, env=self.worker_env(exp),
                             stdout=log, stderr=subprocess.STDOUT)
        self.workers[slot] = p
        self.worker_index[p.pid] = slot
        return p

    def stop_all(self) -> None:
        for p in [*self.workers.values(), *([self.api] if self.api else [])]:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in [*self.workers.values(), *([self.api] if self.api else [])]:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        self.workers.clear()
        self.api = None


def wait_for(check: Any, timeout_s: float, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception:  # noqa: BLE001 - not ready yet
            pass
        time.sleep(0.2)
    raise TimeoutError(what)


def _http(method: str, url: str, body: Any = None, token: str | None = None, timeout: float = 30) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    if token:
        req.add_header("authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        return exc.code, None


# --- sampling ---------------------------------------------------------------------------------


class Sampler(threading.Thread):
    """1 Hz: queue, run states, Postgres contention, Redis, trace storage, process CPU/RSS."""

    def __init__(self, infra: Infra, t0: float) -> None:
        super().__init__(daemon=True)
        self.infra, self.t0 = infra, t0
        self.rows: list[dict[str, Any]] = []
        self.stop_evt = threading.Event()
        self.eng = sa.create_engine(infra.pg_url, pool_size=1, max_overflow=0)

    def _procs(self) -> dict[str, dict[str, float]]:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,%cpu=,rss="], capture_output=True, text=True).stdout
        rows = [list(map(float, line.split())) for line in out.strip().splitlines() if len(line.split()) == 4]
        workers = {p.pid: slot for slot, p in self.infra.workers.items() if p.poll() is None}
        api = self.infra.api.pid if self.infra.api else None
        pm = self.infra.postmaster_pid()
        groups: dict[str, dict[str, float]] = {"workers": {"cpu": 0, "rss_mb": 0}, "api": {"cpu": 0, "rss_mb": 0},
                                               "postgres": {"cpu": 0, "rss_mb": 0}}
        per_worker: dict[str, float] = {}
        for pid, ppid, cpu, rss in rows:
            g = ("workers" if int(pid) in workers else "api" if api and (int(pid) == api or int(ppid) == api)
                 else "postgres" if pm and (int(pid) == pm or int(ppid) == pm) else None)
            if g:
                groups[g]["cpu"] += cpu
                groups[g]["rss_mb"] += rss / 1024
            if int(pid) in workers:
                per_worker[str(workers[int(pid)])] = round(rss / 1024, 1)
        for g in groups.values():
            g["cpu"], g["rss_mb"] = round(g["cpu"], 1), round(g["rss_mb"], 1)
        return {**groups, "worker_rss_mb": per_worker}  # type: ignore[dict-item]

    def run(self) -> None:
        while not self.stop_evt.wait(1.0):
            try:
                self.rows.append(self.sample())
            except Exception as exc:  # noqa: BLE001 - a missed sample is not fatal
                self.rows.append({"t": round(time.monotonic() - self.t0, 2), "error": str(exc)[:200]})

    def sample(self) -> dict[str, Any]:
        r = self.infra.r
        try:
            pending = r.xpending(STREAM, GROUP)["pending"]
        except redis.ResponseError:
            pending = 0
        with self.eng.connect() as c:
            states = dict(c.execute(sa.text("SELECT status, count(*) FROM workflow_runs GROUP BY status")).all())
            act = dict(c.execute(sa.text(
                "SELECT coalesce(state, 'null'), count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() GROUP BY 1")).all())
            waits = c.execute(sa.text(
                "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid) "
                "WHERE NOT l.granted AND a.datname = current_database()")).scalar()
            db = c.execute(sa.text(
                "SELECT xact_commit, xact_rollback, deadlocks, tup_inserted, tup_updated "
                "FROM pg_stat_database WHERE datname = current_database()")).one()
            # What waiting sessions wait on (attributes contention to a statement).
            waiting = c.execute(sa.text(
                "SELECT wait_event_type || ':' || wait_event AS w, left(regexp_replace(query, '\\s+', ' ', 'g'), 70) AS q, "
                "count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active' "
                "AND wait_event_type IN ('Lock', 'LWLock', 'IO') GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 5")).all()
            trace_bytes = c.execute(sa.text("SELECT pg_total_relation_size('trace_events_pg')")).scalar()
            db_bytes = c.execute(sa.text("SELECT pg_database_size(current_database())")).scalar()
        info = r.info("memory")
        return {
            "t": round(time.monotonic() - self.t0, 2),
            "stream_len": r.xlen(STREAM) if r.exists(STREAM) else 0, "stream_pending": pending,
            "runs": states, "pg_conn": act, "pg_lock_waits": waits,
            "pg_waiting": [[w, q, n] for w, q, n in waiting],
            "pg_commits": db.xact_commit, "pg_rollbacks": db.xact_rollback, "pg_deadlocks": db.deadlocks,
            "pg_tup_ins": db.tup_inserted, "pg_tup_upd": db.tup_updated,
            "trace_bytes": trace_bytes, "db_bytes": db_bytes,
            "redis_used_mb": round(info["used_memory"] / 2**20, 2), "redis_keys": r.dbsize(),
            "procs": self._procs(),
        }


# --- the run ------------------------------------------------------------------------------------


@dataclass
class Submission:
    t: float
    cls: str
    status: int
    run_id: str | None
    http_ms: float
    lag_ms: float = 0.0  # actual send time minus scheduled arrival (client-side backlog)


@dataclass
class Event:
    t: float
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)


def run_experiment(exp: Experiment, infra: Infra, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    infra.reset()
    infra.start_api(exp)
    for i in range(exp.workers):
        infra.start_worker(i, exp)
    wait_for(lambda: infra.r.exists(STREAM) or True, 5, "stream")
    # Wait until every worker has joined the consumer group.
    wait_for(lambda: len(infra.r.xinfo_consumers(STREAM, GROUP)) >= exp.workers, 60, "workers")

    status, auth = _http("POST", f"{infra.api_base}/auth/signup",
                         {"name": "Load", "email": f"load-{uuid.uuid4().hex[:8]}@example.com",
                          "password": "load test password 24"})
    assert status == 201, status
    token = auth["access_token"]
    classes = set(exp.mix) | ({"storm"} if exp.storm else set())
    workflows = {}
    for cls in sorted(classes):
        s, wf = _http("POST", f"{infra.api_base}/workflows", {"name": f"load {cls}", "graph": graph(cls)}, token)
        assert s == 201, (cls, s)
        workflows[cls] = wf["id"]

    subs: list[Submission] = []
    events: list[Event] = []
    lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=infra.args.clients)
    timers: list[threading.Timer] = []
    t0 = time.monotonic()
    sampler = Sampler(infra, t0)
    sampler.start()
    now = lambda: round(time.monotonic() - t0, 3)  # noqa: E731

    def submit(cls: str, scheduled: float) -> None:
        started = time.monotonic()
        lag = round((started - t0 - scheduled) * 1000, 1)
        body: dict[str, Any] = {"input": {"query": f"{cls} {uuid.uuid4().hex[:6]}"}}
        if cls in RUN_CONFIG:
            body["run_config"] = RUN_CONFIG[cls]
        s, run = _http("POST", f"{infra.api_base}/workflows/{workflows[cls]}/run", body, token)
        rid = run["id"] if s == 201 else None
        with lock:
            subs.append(Submission(scheduled, cls, s, rid, round((time.monotonic() - started) * 1000, 1), lag))
        if rid and exp.duplicate_frac and rng.random() < exp.duplicate_frac:
            def dup() -> None:
                infra.r.xadd(STREAM, {"job": json.dumps({"run_id": rid, "run_config": body.get("run_config", {})})})
                with lock:
                    events.append(Event(now(), "duplicate", {"run_id": rid}))
            t = threading.Timer(rng.uniform(0.2, 3.0), dup)
            t.start()
            timers.append(t)
        # Cancel while running: target the multi-second classes (a short run
        # finishes before a cancel could reach it).
        if rid and cls in ("long", "storm") and exp.cancel_frac and rng.random() < exp.cancel_frac * 4:
            def cancel() -> None:
                sent = time.time()  # request sent -> run terminal (queued runs end inside the request)
                code, _ = _http("POST", f"{infra.api_base}/runs/{rid}/cancel", None, token)
                with lock:
                    events.append(Event(now(), "cancel", {"run_id": rid, "status": code, "at": sent}))
            t = threading.Timer(rng.uniform(0.5, 2.5), cancel)
            t.start()
            timers.append(t)

    def chaos() -> None:
        assert exp.kill_every_s
        while not stop_chaos.wait(exp.kill_every_s):
            slot = rng.choice(sorted(infra.workers))
            p = infra.workers[slot]
            if p.poll() is None:
                p.send_signal(signal.SIGKILL)
                with lock:
                    events.append(Event(now(), "kill", {"slot": slot, "pid": p.pid}))
            if stop_chaos.wait(exp.restart_after_s):
                break
            np_ = infra.start_worker(slot, exp)
            with lock:
                events.append(Event(now(), "restart", {"slot": slot, "pid": np_.pid}))

    stop_chaos = threading.Event()
    chaos_thread = threading.Thread(target=chaos, daemon=True) if exp.kill_every_s else None
    if chaos_thread:
        chaos_thread.start()

    # Open-loop arrivals: the schedule does not wait for completions.
    step_bounds = []
    cursor = 0.0
    names, weights = zip(*sorted(exp.mix.items()))
    for step in exp.steps:
        end = cursor + step.seconds
        step_bounds.append((cursor, end, step.rate))
        t = cursor
        while step.rate > 0:
            t += rng.expovariate(step.rate)
            if t >= end:
                break
            delay = t - (time.monotonic() - t0)
            if delay > 0:
                time.sleep(delay)
            cls = "storm" if exp.storm and exp.storm[0] <= t < exp.storm[1] else rng.choices(names, weights)[0]
            pool.submit(submit, cls, round(t, 3))
        cursor = end
        rest = cursor - (time.monotonic() - t0)
        if rest > 0:
            time.sleep(rest)
    arrivals_end = now()
    stop_chaos.set()
    if chaos_thread:
        chaos_thread.join()
    for slot, p in list(infra.workers.items()):  # a killed worker may still be awaiting restart
        if p.poll() is not None:
            infra.start_worker(slot, exp)
    pool.shutdown(wait=True)
    for t in timers:
        t.join()

    # Drain: wait for admitted runs to reach a terminal state.
    admitted = [s.run_id for s in subs if s.run_id]
    eng = sa.create_engine(infra.pg_url, pool_size=1, max_overflow=0)
    terminal = ("completed", "failed", "cancelled", "dead_lettered", "needs_reconciliation")
    drain_start = time.monotonic()
    while time.monotonic() - drain_start < exp.drain_timeout_s:
        with eng.connect() as c:
            open_runs = c.execute(sa.text("SELECT count(*) FROM workflow_runs WHERE status NOT IN :t")
                                  .bindparams(sa.bindparam("t", expanding=True)), {"t": list(terminal)}).scalar()
        if open_runs == 0:
            break
        time.sleep(1)
    drain_s = round(time.monotonic() - drain_start, 1)
    time.sleep(1.5)  # last samples and batched trace writes
    sampler.stop_evt.set()
    sampler.join()
    infra.stop_all()
    result = analyze(exp, infra, eng, subs, events, sampler.rows, step_bounds, arrivals_end, drain_s, admitted)
    eng.dispose()
    sampler.eng.dispose()
    return result


# --- analysis ---------------------------------------------------------------------------------


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 1)


def dist(values: list[float]) -> dict[str, Any]:
    return {"n": len(values), "p50": pct(values, .5), "p95": pct(values, .95), "p99": pct(values, .99),
            "max": pct(values, 1.0)}


def slope_per_min(points: list[tuple[float, float]]) -> float | None:
    if len(points) < 10:
        return None
    xs, ys = zip(*points)
    mx, my = statistics.mean(xs), statistics.mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return round(60 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 3) if den else None


def analyze(exp: Experiment, infra: Infra, eng: sa.Engine, subs: list[Submission], events: list[Event],
            rows: list[dict[str, Any]], step_bounds: list[tuple[float, float, float]], arrivals_end: float,
            drain_s: float, admitted: list[str]) -> dict[str, Any]:
    with eng.connect() as c:
        runs = c.execute(sa.text(
            "SELECT r.id::text, w.name, r.status, r.termination_reason, r.attempt_count, r.created_at, "
            "r.started_at, r.completed_at, r.cancel_requested_at FROM workflow_runs r "
            "JOIN workflows w ON w.id = r.workflow_id")).all()
        steps = c.execute(sa.text("SELECT run_id::text, worker_id, attempts_json FROM node_executions")).all()
        dup_tickets = c.execute(sa.text(
            "SELECT count(*) FROM (SELECT idempotency_key FROM mock_tickets GROUP BY idempotency_key "
            "HAVING count(*) > 1) d")).scalar()
        tickets = c.execute(sa.text("SELECT count(*) FROM mock_tickets")).scalar()
        # The unique key makes duplicate keys impossible by construction; the
        # meaningful check is one ticket per run (a re-execution with a fresh
        # key would show up here).
        multi_ticket_runs = c.execute(sa.text(
            "SELECT count(*) FROM (SELECT run_id FROM mock_tickets GROUP BY run_id HAVING count(*) > 1) d")).scalar()
        missing_ticket_runs = c.execute(sa.text(
            "SELECT count(*) FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id "
            "WHERE w.name = 'load side_effect' AND r.status = 'completed' "
            "AND NOT EXISTS (SELECT 1 FROM mock_tickets t WHERE t.run_id = r.id)")).scalar()
        side_effect_completed = c.execute(sa.text(
            "SELECT count(*) FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id "
            "WHERE w.name = 'load side_effect' AND r.status = 'completed'")).scalar()
        recovered_events = c.execute(sa.text(
            "SELECT count(*) FROM trace_events_pg WHERE event_type = 'run_recovered'")).scalar()
        trace_rows = c.execute(sa.text("SELECT count(*) FROM trace_events_pg")).scalar()
        retries = c.execute(sa.text("SELECT count(*) FROM trace_events_pg WHERE event_type = 'retry_scheduled'")).scalar()
        fallbacks = c.execute(sa.text("SELECT count(*) FROM trace_events_pg WHERE event_type = 'fallback_used'")).scalar()
    base = min((r.created_at for r in runs), default=None)
    rel = lambda ts: (ts - base).total_seconds() if ts and base else None  # noqa: E731
    by_cls: dict[str, list[Any]] = {}
    for r in runs:
        by_cls.setdefault(r.name.removeprefix("load "), []).append(r)

    def run_stats(rs: list[Any]) -> dict[str, Any]:
        done = [r for r in rs if r.status == "completed"]
        return {
            "runs": len(rs), "status": dict(sorted(_count(r.status for r in rs).items())),
            "e2e_ms": dist([(r.completed_at - r.created_at).total_seconds() * 1000 for r in done]),
            "queue_wait_ms": dist([(r.started_at - r.created_at).total_seconds() * 1000 for r in rs if r.started_at]),
        }

    completed = [r for r in runs if r.status == "completed"]
    # Throughput over the arrival window (steady part: skip the first 10 %).
    lo = arrivals_end * 0.1
    window = [r for r in completed if r.completed_at and lo <= rel(r.completed_at) <= arrivals_end]
    throughput = round(len(window) / max(arrivals_end - lo, 1e-9), 3)

    # Per step (saturation sweeps): offered vs achieved, queue growth, waits.
    step_rows = []
    for a, b, rate in step_bounds:
        sub_in = [s for s in subs if a <= s.t < b]
        done_in = [r for r in completed if r.completed_at and a <= (rel(r.completed_at) or -1) < b]
        ids = {s.run_id for s in sub_in if s.run_id}
        waits = [(r.started_at - r.created_at).total_seconds() * 1000 for r in runs if r.id in ids and r.started_at]
        e2e = [(r.completed_at - r.created_at).total_seconds() * 1000 for r in completed if r.id in ids]
        depth = [x.get("runs", {}).get("queued", 0) for x in rows if "runs" in x and a <= x["t"] < b]
        step_rows.append({
            "offered_per_s": rate, "submitted": len(sub_in),
            "rejected_429": sum(1 for s in sub_in if s.status == 429),
            "api_submit_ms": dist([s.http_ms for s in sub_in]),
            "client_lag_ms": dist([s.lag_ms for s in sub_in]),
            "completed_per_s": round(len(done_in) / (b - a), 2),
            "queued_start": depth[0] if depth else None, "queued_end": depth[-1] if depth else None,
            "queue_wait_ms": dist(waits), "e2e_ms": dist(e2e),
        })

    # Recovery latency: kill -> first step started by a later attempt of a run.
    kills = sorted(e.t for e in events if e.kind == "kill")
    recovery_ms: list[float] = []
    if kills and base:
        first_retry: dict[str, float] = {}  # run -> first step started by attempt >= 2
        for run_id, _, attempts in steps:
            for att in attempts or []:
                if (att.get("run_attempt") or 1) >= 2 and att.get("started_at"):
                    t = rel(datetime.fromisoformat(att["started_at"]))
                    if t is not None:
                        first_retry[run_id] = min(t, first_retry.get(run_id, t))
        for t in first_retry.values():
            prior = [k for k in kills if k <= t]
            if prior:
                recovery_ms.append(round((t - prior[-1]) * 1000, 1))
    # Fairness: steps executed per worker slot (restarted processes keep their slot).
    pid_slot = infra.worker_index
    per_slot: dict[int, int] = {}
    for _, worker_id, _ in steps:
        try:
            pid = int(str(worker_id).split(":")[1])
        except (IndexError, ValueError):
            continue
        slot = pid_slot.get(pid)
        if slot is not None:
            per_slot[slot] = per_slot.get(slot, 0) + 1
    shares = list(per_slot.values())
    jain = round(sum(shares) ** 2 / (len(shares) * sum(x * x for x in shares)), 3) if shares else None

    ok = [x for x in rows if "runs" in x]
    def series(key: str) -> list[float]:
        return [x[key] for x in ok if key in x]
    commits = series("pg_commits")
    duration = (ok[-1]["t"] - ok[0]["t"]) if len(ok) > 1 else 1
    worker_rss = [(x["t"], x["procs"]["workers"]["rss_mb"] / max(1, len(x["procs"]["worker_rss_mb"]))) for x in ok
                  if x["t"] <= arrivals_end and x["procs"]["worker_rss_mb"]]
    cancels = [e for e in events if e.kind == "cancel"]
    by_id = {r.id: r for r in runs}
    cancel_ms = [round((by_id[e.detail["run_id"]].completed_at.timestamp() - e.detail["at"]) * 1000, 1)
                 for e in cancels if e.detail.get("run_id") in by_id
                 and by_id[e.detail["run_id"]].status == "cancelled" and by_id[e.detail["run_id"]].completed_at]
    out = {
        "experiment": asdict(exp),
        "arrivals_s": arrivals_end, "drain_s": drain_s,
        "submitted": len(subs), "admitted": len(admitted),
        "rejected_429": sum(1 for s in subs if s.status == 429),
        "submit_errors": sum(1 for s in subs if s.status not in (201, 429)),
        "api_submit_ms": dist([s.http_ms for s in subs]),
        "client_lag_ms": dist([s.lag_ms for s in subs]),
        "completion_rate": round(len(completed) / len(admitted), 4) if admitted else None,
        "terminal_rate": round(sum(1 for r in runs if r.status in ("completed", "failed", "cancelled"))
                               / len(admitted), 4) if admitted else None,
        "throughput_runs_per_s": throughput,
        "overall": run_stats(list(runs)),
        "by_class": {k: run_stats(v) for k, v in sorted(by_cls.items())},
        "steps": step_rows,
        "faults": {
            "kills": len(kills), "duplicates_published": sum(1 for e in events if e.kind == "duplicate"),
            "cancels_requested": len(cancels),
            "cancel_responses": _count(str(e.detail.get("status")) for e in cancels),
            "cancelled_runs": sum(1 for r in runs if r.status == "cancelled"),
            "cancel_to_terminal_ms": dist(cancel_ms),
            "recovered_runs": sum(1 for r in runs if (r.attempt_count or 0) > 1),
            "run_recovered_events": recovered_events,
            "recovery_latency_ms": dist(recovery_ms),
            "retry_events": retries, "fallback_events": fallbacks,
        },
        "side_effects": {"tickets": tickets, "side_effect_runs_completed": side_effect_completed,
                         "duplicate_ticket_keys": dup_tickets, "runs_with_more_than_one_ticket": multi_ticket_runs,
                         "completed_runs_without_ticket": missing_ticket_runs},
        "fairness": {"steps_per_worker_slot": dict(sorted(per_slot.items())), "jain_index": jain},
        "database": {
            "commits_per_s": round((commits[-1] - commits[0]) / duration, 1) if len(commits) > 1 else None,
            "rollbacks": (series("pg_rollbacks")[-1] - series("pg_rollbacks")[0]) if ok else None,
            "deadlocks": (series("pg_deadlocks")[-1] - series("pg_deadlocks")[0]) if ok else None,
            "lock_waits": {"mean": round(statistics.mean(series("pg_lock_waits")), 2) if ok else None,
                           "max": max(series("pg_lock_waits"), default=None)},
            "top_waits": _top_waits(ok),
            "connections_max": max((sum(x["pg_conn"].values()) for x in ok), default=None),
            "idle_in_tx_max": max((x["pg_conn"].get("idle in transaction", 0) for x in ok), default=None),
            "size_mb": {"start": round(ok[0]["db_bytes"] / 2**20, 1), "end": round(ok[-1]["db_bytes"] / 2**20, 1)}
            if ok else None,
        },
        "queue": {
            "queued_max": max((x["runs"].get("queued", 0) for x in ok), default=None),
            "stream_len": {"start": ok[0]["stream_len"], "max": max(series("stream_len")), "end": ok[-1]["stream_len"]}
            if ok else None,
            "stream_pending_max": max(series("stream_pending"), default=None),
        },
        "redis": {"used_mb": {"start": ok[0]["redis_used_mb"], "max": max(series("redis_used_mb")),
                              "end": ok[-1]["redis_used_mb"]} if ok else None,
                  "keys_end": ok[-1]["redis_keys"] if ok else None},
        "trace_storage": {
            "rows": trace_rows, "mb_end": round(ok[-1]["trace_bytes"] / 2**20, 2) if ok else None,
            "bytes_per_completed_run": round(ok[-1]["trace_bytes"] / max(1, len(completed))) if ok else None,
        },
        "resources": {
            g: {"cpu_pct_mean": round(statistics.mean(x["procs"][g]["cpu"] for x in ok), 1) if ok else None,
                "cpu_pct_max": max((x["procs"][g]["cpu"] for x in ok), default=None),
                "rss_mb_max": max((x["procs"][g]["rss_mb"] for x in ok), default=None)}
            for g in ("workers", "api", "postgres")
        },
        "memory_growth": {"worker_rss_mb_per_min": slope_per_min(worker_rss),
                          "worker_rss_mb_start": worker_rss[0][1] if worker_rss else None,
                          "worker_rss_mb_end": worker_rss[-1][1] if worker_rss else None},
        "stuck_runs": sum(1 for r in runs if r.status in ("queued", "running")),
    }
    return {"summary": out, "timeline": rows, "events": [asdict(e) for e in events]}


def _top_waits(rows: list[dict[str, Any]], n: int = 6) -> list[dict[str, Any]]:
    """Session-samples spent waiting, by wait event and statement (1 Hz sampling)."""
    agg: dict[tuple[str, str], int] = {}
    for x in rows:
        for w, q, k in x.get("pg_waiting", []):
            agg[(w, q)] = agg.get((w, q), 0) + k
    top = sorted(agg.items(), key=lambda kv: -kv[1])[:n]
    return [{"wait": w, "statement": q, "session_samples": k} for (w, q), k in top]


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def environment() -> dict[str, Any]:
    def sh(args: list[str]) -> str:
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""
    return {"cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]), "cores": os.cpu_count(),
            "mem_gb": round(int(sh(["sysctl", "-n", "hw.memsize"]) or 0) / 2**30, 1),
            "postgres": sh(["postgres", "--version"]), "python": sys.version.split()[0],
            "load_avg_start": os.getloadavg()}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--experiment", default="smoke")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--rate", type=float, help="arrival rate for experiments defined relative to capacity")
    ap.add_argument("--rates", help="comma-separated step rates (arrivals/s), replacing the experiment's steps")
    ap.add_argument("--step-seconds", type=float, default=45.0, help="duration of each --rates step")
    ap.add_argument("--slots", type=int, help="WORKER_MAX_CONCURRENT_RUNS per worker")
    ap.add_argument("--seconds", type=float, help="override the duration of single-step experiments")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--out", default=str(HERE / "results" / "phase24"))
    ap.add_argument("--pg-url", default="")
    ap.add_argument("--pg-port", type=int, default=5499)
    ap.add_argument("--pg-dir", default=str(Path(tempfile.gettempdir()) / "stagehand-soak-pg"))
    ap.add_argument("--keep-pg", action="store_true")
    ap.add_argument("--redis-base", default="redis://localhost:6379")
    ap.add_argument("--api-port", type=int, default=8013)
    ap.add_argument("--api-workers", type=int, default=1, help="uvicorn worker processes")
    ap.add_argument("--clients", type=int, default=64, help="concurrent HTTP clients in the load generator")
    ap.add_argument("--seed", type=int, default=24)
    args = ap.parse_args()
    if args.list:
        for name, e in EXPERIMENTS.items():
            print(f"{name:18} {sum(s.seconds for s in e.steps):5.0f}s  {e.notes}")
        return
    exp = EXPERIMENTS[args.experiment]
    if args.rate is not None:
        rates = {"backpressure": [args.rate * 0.5, args.rate * 2, args.rate * 0.5]}.get(exp.name)
        exp.steps = [Step(s.seconds, r) for s, r in zip(exp.steps, rates)] if rates else \
            [Step(s.seconds, args.rate if s.rate == 0 else s.rate) for s in exp.steps]
    if args.rates:
        exp.steps = [Step(args.step_seconds, float(r)) for r in args.rates.split(",")]
    if any(s.rate == 0 for s in exp.steps):
        sys.exit(f"{exp.name} needs --rate (arrivals/s); measure capacity with --experiment saturation first")
    if args.seconds and len(exp.steps) == 1:
        exp.steps = [Step(args.seconds, exp.steps[0].rate)]
    if args.workers:
        exp.workers = args.workers
    if args.slots:
        exp.worker_slots = args.slots
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    logdir = Path(tempfile.mkdtemp(prefix=f"soak-{exp.name}-"))
    infra = Infra(args, logdir)
    infra.start_pg()
    try:
        result = run_experiment(exp, infra, args.seed)
    finally:
        infra.stop_all()
        infra.stop_pg()
    result["summary"]["environment"] = environment()
    result["summary"]["logs"] = str(logdir)
    result["summary"]["load_generator"] = {"clients": args.clients, "api_workers": args.api_workers}
    (out / f"{exp.name}.json").write_text(json.dumps(result["summary"], indent=2, default=str) + "\n")
    with (out / f"{exp.name}.timeline.jsonl").open("w") as f:
        for row in result["timeline"]:
            f.write(json.dumps(row, default=str) + "\n")
    s = result["summary"]
    print(json.dumps({k: s[k] for k in ("submitted", "admitted", "rejected_429", "completion_rate",
                                        "throughput_runs_per_s", "stuck_runs", "drain_s")}, indent=2))
    print(json.dumps(s["steps"], indent=1)[:3000])


if __name__ == "__main__":
    main()
