#!/usr/bin/env bash
# Clean installation check (Phase 26): install the committed tree from scratch,
# following README "Local setup" / "Backend API" / "Worker" / "Frontend", then
# run every suite, start the services, and check health, graceful worker
# shutdown and crash recovery.
#
# Isolation:
#   - a fresh `git archive HEAD` copy in a temporary directory (new venvs, npm ci);
#   - database stagehand_clean_check (guarded; dropped at the end);
#   - Redis logical DB 9 (guarded flush);
#   - API on a free port.
# It reuses the already-running Stagehand Postgres/Redis containers: it does
# not run `make up` (a second compose project would collide with their fixed
# names) and touches no other containers.
#
# Usage: scripts/clean_install_check.sh   (needs python3.12, node 20+, Stagehand's Postgres + Redis)
#        WORKTREE=1 scripts/clean_install_check.sh   # the working tree (tracked + untracked, not ignored)
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/stagehand-clean-XXXX")"
DB=stagehand_clean_check
PY="${PYTHON:-python3.12}"
PG_PORT="$(grep -E '^POSTGRES_PORT=' "$REPO/.env" 2>/dev/null | cut -d= -f2 || true)"
PG_PORT="${PG_PORT:-5432}"
log() { printf '\n==> %s\n' "$*"; }
PIDS=()
cleanup() {
  for p in "${PIDS[@]:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null || true; done
  if [[ -x "$WORK/src/apps/api/.venv/bin/python" ]]; then
    (cd "$WORK/src/apps/api" && .venv/bin/python - <<EOF || true
import os, redis, sqlalchemy as sa
from app.config import get_settings
s = get_settings(); assert s.postgres_db == "$DB"
url = s.effective_database_url.rsplit("/", 1)[0] + "/postgres"
with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as c:
    c.execute(sa.text('DROP DATABASE IF EXISTS "$DB" WITH (FORCE)'))
assert s.redis_url.endswith("/9"); redis.Redis.from_url(s.redis_url).flushdb()
EOF
    )
  fi
  [[ "${KEEP:-0}" == "1" ]] || rm -rf "$WORK"
}
trap 'rc=$?; cleanup; exit $rc' EXIT

mkdir -p "$WORK/src"
if [[ "${WORKTREE:-0}" == "1" ]]; then
  log "fresh copy of the working tree (based on $(git -C "$REPO" rev-parse --short HEAD)) in $WORK/src"
  (cd "$REPO" && git ls-files -z -co --exclude-standard | tar --null -T - -cf -) | tar -x -C "$WORK/src"
else
  log "fresh copy of $(git -C "$REPO" rev-parse --short HEAD) in $WORK/src"
  git -C "$REPO" archive HEAD | tar -x -C "$WORK/src"
fi
cd "$WORK/src"

log "env file (README step 2), pointed at an isolated database"
cp .env.example .env
sed -i.bak -e "s/^POSTGRES_PORT=.*/POSTGRES_PORT=$PG_PORT/" -e "s/^POSTGRES_DB=.*/POSTGRES_DB=$DB/" \
  -e "s#^REDIS_URL=.*#REDIS_URL=redis://localhost:6379/9#" .env && rm .env.bak

log "api: venv, install, create database, migrate"
cd apps/api
"$PY" -m venv .venv && .venv/bin/pip install -q -e ".[dev]"
.venv/bin/python - <<EOF
import sqlalchemy as sa
from app.config import get_settings
s = get_settings(); assert s.postgres_db == "$DB", s.postgres_db
url = s.effective_database_url.rsplit("/", 1)[0] + "/postgres"
with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as c:
    c.execute(sa.text('DROP DATABASE IF EXISTS "$DB" WITH (FORCE)')); c.execute(sa.text('CREATE DATABASE "$DB"'))
EOF
.venv/bin/alembic upgrade head
.venv/bin/alembic current | tail -1
.venv/bin/ruff --version && .venv/bin/ruff check app tests alembic benchmarks
.venv/bin/pytest -q | tail -1

log "worker: venv, install, tests"
cd ../worker
"$PY" -m venv .venv && .venv/bin/pip install -q -e ".[dev]"
.venv/bin/ruff --version && .venv/bin/ruff check worker tests evals demos benchmarks/infra_bench.py benchmarks/legacy_worker.py benchmarks/soak.py
.venv/bin/pytest -q | tail -1

log "web: npm ci, tests, build"
cd ../web
npm ci --silent --no-audit --no-fund
npm test --silent 2>&1 | grep -E "Tests" | tail -1
npm run build --silent >/dev/null && echo "build ok ($(du -sh dist | cut -f1))"

log "services: API + worker, health"
cd ../api
PORT="$(.venv/bin/python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
export TRACE_STORAGE=postgres CLICKHOUSE_ENABLED=false MODEL_PROVIDER=mock
.venv/bin/uvicorn app.main:app --port "$PORT" >"$WORK/api.log" 2>&1 & PIDS+=($!)
for _ in $(seq 60); do curl -fs "http://127.0.0.1:$PORT/health" >/dev/null && break; sleep 0.5; done
curl -fs "http://127.0.0.1:$PORT/health"; echo
curl -fs "http://127.0.0.1:$PORT/health/db"; echo
curl -fs "http://127.0.0.1:$PORT/health/redis"; echo

cd ../worker
start_worker() {
  LEASE_TTL_SECONDS=4 HEARTBEAT_INTERVAL_SECONDS=1 VISIBILITY_TIMEOUT_MS=4000 RECLAIM_INTERVAL_SECONDS=1 \
    SHUTDOWN_GRACE_SECONDS=20 .venv/bin/python -m worker.main >>"$WORK/worker-$1.log" 2>&1 &
  echo $!
}
W1="$(start_worker 1)"; PIDS+=("$W1")
for _ in $(seq 60); do grep -q "consuming stream" "$WORK/worker-1.log" && break; sleep 0.5; done

log "graceful shutdown, then crash recovery"
.venv/bin/python - "$PORT" "$W1" "$WORK" <<'EOF'
import json, os, signal, subprocess, sys, time, urllib.request
port, w1, work = sys.argv[1], int(sys.argv[2]), sys.argv[3]
base = f"http://127.0.0.1:{port}"
def http(m, p, b=None, t=""):
    r = urllib.request.Request(base + p, data=json.dumps(b).encode() if b is not None else None, method=m,
                               headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {t}"} if t else {})})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.loads(resp.read() or b"null")
tok = http("POST", "/auth/signup", {"name": "c", "email": "clean@example.com", "password": "clean install check"})["access_token"]
slow = {"nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
                  {"id": "a", "type": "agent", "position": {"x": 1, "y": 0}, "config": {"prompt": "x", "mockDelayMs": 3000}},
                  {"id": "b", "type": "agent", "position": {"x": 2, "y": 0}, "config": {"prompt": "y", "mockDelayMs": 3000}},
                  {"id": "out", "type": "output", "position": {"x": 3, "y": 0}, "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "a", "target": "b"},
                  {"id": "3", "source": "b", "target": "out"}]}
wf = http("POST", "/workflows", {"name": "slow", "graph": slow}, tok)
def wait(rid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        r = http("GET", f"/runs/{rid}", t=tok)
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.3)
    return r
def running(rid):
    for _ in range(100):
        if http("GET", f"/runs/{rid}", t=tok)["status"] == "running":
            return
        time.sleep(0.1)

# 1. SIGTERM mid-run: the worker finishes the run within its grace period, then exits 0.
run = http("POST", f"/workflows/{wf['id']}/run", {"input": {}}, tok)
running(run["id"]); time.sleep(1)
os.kill(w1, signal.SIGTERM)
t0 = time.time()
while time.time() - t0 < 30:
    try:
        os.kill(w1, 0); time.sleep(0.2)
    except ProcessLookupError:
        break
r = wait(run["id"], 5)
print(f"graceful: worker exited after {time.time()-t0:.1f}s; run {r['status']} with attempt_count={r.get('attempt_count')}")
assert r["status"] == "completed" and r.get("attempt_count") == 1, r

# 2. SIGKILL mid-run: a second worker recovers the run after the lease expires.
env = {**os.environ, "LEASE_TTL_SECONDS": "4", "HEARTBEAT_INTERVAL_SECONDS": "1", "VISIBILITY_TIMEOUT_MS": "4000",
       "RECLAIM_INTERVAL_SECONDS": "1"}
spawn = lambda n: subprocess.Popen([".venv/bin/python", "-m", "worker.main"], env=env,
                                   stdout=open(f"{work}/worker-{n}.log", "a"), stderr=subprocess.STDOUT)
w2 = spawn(2)
for _ in range(120):
    if "consuming stream" in open(f"{work}/worker-2.log").read(): break
    time.sleep(0.25)
run = http("POST", f"/workflows/{wf['id']}/run", {"input": {}}, tok)
running(run["id"]); time.sleep(1)
w2.kill(); w2.wait()
w3 = spawn(3)
r = wait(run["id"], 60)
print(f"recovery: run {r['status']} on attempt {r.get('attempt_count')}")
assert r["status"] == "completed" and r.get("attempt_count") == 2, r
w3.terminate(); w3.wait(timeout=30)
print(f"worker 3 exit code after SIGTERM: {w3.returncode}")
EOF
log "clean installation check passed"
