"""Check that an existing installation upgrades safely (Phase 26).

1. Extract an older version with ``git archive`` (the working tree is not touched).
2. Migrate an isolated database with the OLD code and seed it through the OLD API
   (an account, a workflow, a run; with ``--old-worker`` the old worker completes it).
3. Migrate it with the CURRENT code (``alembic upgrade head``).
4. Verify through the CURRENT API and worker: the old password signs in, the data
   is readable, an old queued run is executed, old traces are readable, replay
   and new runs work, and new features (webhooks) work on the upgraded schema.

Isolation: database ``stagehand_upgrade_check`` (guarded name, dropped at the end),
Redis logical DB 10 (guarded flush), random ports, mock inference.

Usage (repo root; Stagehand's Postgres and Redis running):
  apps/api/.venv/bin/python scripts/upgrade_check.py --from main
  apps/api/.venv/bin/python scripts/upgrade_check.py --from runtime-hardening --old-worker
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
API_PY = str(REPO / "apps" / "api" / ".venv" / "bin" / "python")
WORKER_PY = str(REPO / "apps" / "worker" / ".venv" / "bin" / "python")
DB = "stagehand_upgrade_check"
REDIS_DB = 10


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pg() -> dict[str, str]:
    values = {"POSTGRES_HOST": "localhost", "POSTGRES_PORT": "5432", "POSTGRES_USER": "stagehand",
              "POSTGRES_PASSWORD": "stagehand"}
    env_file = REPO / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() in values:
                values[k.strip()] = v.strip().strip("'\"")
    return values


def _http(method: str, url: str, body: Any = None, token: str = "") -> tuple[int, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def _wait(check: Any, what: str, timeout: float = 60) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            v = check()
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    raise TimeoutError(what)


class Check:
    def __init__(self, ref: str, workdir: Path) -> None:
        self.ref, self.workdir = ref, workdir
        self.old = workdir / "old"
        self.procs: list[subprocess.Popen] = []
        self.env = {**os.environ, **_pg(), "DATABASE_URL": "", "POSTGRES_DB": DB,
                    "REDIS_URL": f"redis://localhost:6379/{REDIS_DB}", "APP_ENV": "development",
                    "TRACE_STORAGE": "postgres", "CLICKHOUSE_ENABLED": "false", "MODEL_PROVIDER": "mock",
                    "CHEAP_MODEL_NAME": "", "STRONG_MODEL_NAME": "", "OPENAI_API_KEY": "",
                    "JWT_SECRET_KEY": secrets.token_hex(32), "AUTH_RATE_LIMIT_PER_MINUTE": "1000",
                    "DISPATCH_GRACE_SECONDS": "1", "SWEEP_INTERVAL_SECONDS": "2", "STAGEHAND_FAULTS": "",
                    # Runs queued by a version older than the durable queue (Program I, migration
                    # 0012) sit in a legacy Redis list nobody reads; 0012 marked them dispatched.
                    # The sweeper re-publishes them after REDISPATCH_AFTER_SECONDS (default 300);
                    # shortened here so the check does not wait 5 minutes.
                    "REDISPATCH_AFTER_SECONDS": "20"}
        self.log: list[str] = []

    def note(self, msg: str) -> None:
        print(msg, flush=True)
        self.log.append(msg)

    def extract(self) -> None:
        raw = subprocess.run(["git", "archive", self.ref, "apps/api", "apps/worker"], cwd=REPO, check=True,
                             capture_output=True).stdout
        with tarfile.open(fileobj=BytesIO(raw)) as tar:
            tar.extractall(self.old, filter="data")
        self.note(f"extracted {self.ref} ({subprocess.run(['git', 'rev-parse', '--short', self.ref], cwd=REPO,
                  capture_output=True, text=True).stdout.strip()})")

    def sql(self, code: str) -> None:
        subprocess.run([API_PY, "-c", code], cwd=REPO / "apps" / "api", env=self.env, check=True, capture_output=True)

    def reset(self, drop_only: bool = False) -> None:
        self.sql(f"""
import os, redis, sqlalchemy as sa
from sqlalchemy.engine import URL
db = os.environ["POSTGRES_DB"]; assert db == "{DB}", db
url = URL.create("postgresql+psycopg2", username=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                 host=os.environ["POSTGRES_HOST"], port=int(os.environ["POSTGRES_PORT"]), database="postgres")
with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as c:
    c.execute(sa.text(f'DROP DATABASE IF EXISTS "{{db}}" WITH (FORCE)'))
    if not {drop_only}: c.execute(sa.text(f'CREATE DATABASE "{{db}}"'))
r = os.environ["REDIS_URL"]; assert r.endswith("/{REDIS_DB}"), r; redis.Redis.from_url(r).flushdb()
""")

    def alembic(self, api_dir: Path) -> str:
        subprocess.run([API_PY, "-m", "alembic", "upgrade", "head"], cwd=api_dir, env=self.env, check=True,
                       capture_output=True)
        out = subprocess.run([API_PY, "-m", "alembic", "current"], cwd=api_dir, env=self.env, check=True,
                             capture_output=True, text=True).stdout.strip().split()
        return out[0] if out else "?"

    def spawn(self, name: str, args: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.Popen:
        log = open(self.workdir / f"{name}.log", "w")  # noqa: SIM115
        p = subprocess.Popen(args, cwd=cwd, env=env or self.env, stdout=log, stderr=subprocess.STDOUT)
        self.procs.append(p)
        return p

    def api(self, api_dir: Path, name: str) -> tuple[subprocess.Popen, str]:
        port = _port()
        p = self.spawn(name, [API_PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                       api_dir)
        base = f"http://127.0.0.1:{port}"
        _wait(lambda: _http("GET", f"{base}/health")[0] == 200, f"{name} /health")
        return p, base

    def worker(self, worker_dir: Path, name: str) -> subprocess.Popen:
        p = self.spawn(name, [WORKER_PY, "-m", "worker.main"], worker_dir)
        _wait(lambda: "consuming" in (self.workdir / f"{name}.log").read_text(), f"{name} start", 60)
        return p

    @staticmethod
    def stop(p: subprocess.Popen) -> None:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()

    def run(self, old_worker: bool) -> dict[str, Any]:
        result: dict[str, Any] = {"from": self.ref}
        self.extract()
        self.reset()
        result["old_revision"] = self.alembic(self.old / "apps" / "api")
        self.note(f"old schema at {result['old_revision']}")

        # Seed through the OLD API.
        old_api, base = self.api(self.old / "apps" / "api", "old-api")
        email, password = f"upgrade-{secrets.token_hex(4)}@example.com", "upgrade check password"
        status, auth = _http("POST", f"{base}/auth/signup", {"name": "Upgrade", "email": email, "password": password})
        assert status == 201, (status, auth)
        token = auth["access_token"]
        graph = {"nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                           {"id": "ag", "type": "agent", "position": {"x": 1, "y": 0},
                            "config": {"prompt": "Summarize: {{query}}", "modelPolicy": "cheap"}},
                           {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}}],
                 "edges": [{"id": "a", "source": "in", "target": "ag"}, {"id": "b", "source": "ag", "target": "out"}]}
        status, wf = _http("POST", f"{base}/workflows", {"name": "made before the upgrade", "graph": graph}, token)
        assert status == 201, (status, wf)
        status, run = _http("POST", f"{base}/workflows/{wf['id']}/run", {"input": {"query": "old run"}}, token)
        assert status == 201, (status, run)
        old_events = 0
        if old_worker:
            w = self.worker(self.old / "apps" / "worker", "old-worker")
            done = _wait(lambda: (lambda r: r if r["status"] not in ("queued", "running") else None)(
                _http("GET", f"{base}/runs/{run['id']}", token=token)[1]), "old run", 60)
            time.sleep(1)
            old_events = len(_http("GET", f"{base}/runs/{run['id']}/trace", token=token)[1] or [])
            self.stop(w)
            self.note(f"old worker completed the run: {done['status']}, {old_events} trace events")
        self.stop(old_api)
        result["seeded"] = {"workflow": wf["id"], "run": run["id"], "old_run_executed_by_old_worker": old_worker,
                            "old_trace_events": old_events}

        # Upgrade with the CURRENT code.
        result["new_revision"] = self.alembic(REPO / "apps" / "api")
        self.note(f"upgraded to {result['new_revision']}")
        claim = subprocess.run([API_PY, str(REPO / "scripts" / "claim_orphans.py"), "--email", email],
                               cwd=REPO / "apps" / "api", env=self.env, capture_output=True, text=True)
        result["claim_orphans"] = claim.stdout.strip().splitlines()[:2]

        new_api, base = self.api(REPO / "apps" / "api", "new-api")
        self.worker(REPO / "apps" / "worker", "new-worker")
        checks: dict[str, Any] = {}
        status, auth = _http("POST", f"{base}/auth/signin", {"email": email, "password": password})
        checks["old_password_signs_in"] = status == 200
        token = auth["access_token"]
        checks["workflow_visible"] = any(w["id"] == wf["id"] for w in _http("GET", f"{base}/workflows", token=token)[1])
        old_run = _wait(lambda: (lambda r: r if r["status"] not in ("queued", "running") else None)(
            _http("GET", f"{base}/runs/{run['id']}", token=token)[1]), "old run under new code", 90)
        checks["old_run_status"] = old_run["status"]
        time.sleep(1)
        checks["old_run_trace_events"] = len(_http("GET", f"{base}/runs/{run['id']}/trace", token=token)[1] or [])
        status, new_run = _http("POST", f"{base}/workflows/{wf['id']}/run", {"input": {"query": "new run"}}, token)
        new_run = _wait(lambda: (lambda r: r if r["status"] not in ("queued", "running") else None)(
            _http("GET", f"{base}/runs/{new_run['id']}", token=token)[1]), "new run", 60)
        checks["new_run_status"] = new_run["status"]
        status, replay = _http("POST", f"{base}/runs/{run['id']}/replay", {}, token)
        replay = _wait(lambda: (lambda r: r if r["status"] not in ("queued", "running") else None)(
            _http("GET", f"{base}/runs/{replay['id']}", token=token)[1]), "replay", 60)
        checks["replay_of_old_run"] = replay["status"]
        checks["webhook_enable"] = _http("POST", f"{base}/workflows/{wf['id']}/webhook", None, token)[0]
        result["checks"] = checks
        ok = (checks["old_password_signs_in"] and checks["workflow_visible"] and checks["old_run_status"] == "completed"
              and checks["old_run_trace_events"] > 0 and checks["new_run_status"] == "completed"
              and checks["replay_of_old_run"] == "completed" and checks["webhook_enable"] == 200)
        result["ok"] = bool(ok)
        return result

    def cleanup(self, keep: bool) -> None:
        for p in self.procs:
            self.stop(p)
        if not keep:
            self.reset(drop_only=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="ref", required=True, help="git ref of the installed version")
    ap.add_argument("--old-worker", action="store_true", help="complete a run with the old worker before upgrading")
    ap.add_argument("--keep", action="store_true", help="keep the database and logs")
    ap.add_argument("--out", help="write the result JSON here")
    args = ap.parse_args()
    workdir = Path(tempfile.mkdtemp(prefix="stagehand-upgrade-"))
    check = Check(args.ref, workdir)
    try:
        result = check.run(args.old_worker)
    finally:
        check.cleanup(args.keep)
    print(json.dumps(result, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    print(f"logs: {workdir}")
    sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
