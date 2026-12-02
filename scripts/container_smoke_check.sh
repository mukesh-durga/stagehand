#!/usr/bin/env bash
# Container smoke check (Phase 26): the built stagehand-api / stagehand-worker images,
# configured from .env.example (blank values included), on Stagehand's compose
# network, against isolated resources:
#   Postgres DB stagehand_container_check, Redis DB 11, ClickHouse DB stagehand_rc_check.
# Only containers named stagehand-rc-* are created and removed.
#
# Usage (Stagehand's postgres/redis/clickhouse containers running):
#   docker build -t stagehand-api apps/api && docker build -t stagehand-worker apps/worker
#   scripts/container_smoke_check.sh
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB=stagehand_container_check
CHDB=stagehand_rc_check
NET=stagehand_default
PGU="$(grep -E '^POSTGRES_USER=' "$REPO/.env" | cut -d= -f2)"
PGP="$(grep -E '^POSTGRES_PASSWORD=' "$REPO/.env" | cut -d= -f2)"
ENVF="$(mktemp)"; grep -E '^[A-Z_]+=' "$REPO/.env.example" > "$ENVF"
cleanup() {
  docker rm -f stagehand-rc-api stagehand-rc-worker >/dev/null 2>&1 || true
  docker exec stagehand-postgres psql -U "$PGU" -d postgres -qc "DROP DATABASE IF EXISTS $DB WITH (FORCE)" || true
  docker exec stagehand-redis redis-cli -n 11 flushdb >/dev/null || true
  docker exec stagehand-clickhouse clickhouse-client -q "DROP DATABASE IF EXISTS $CHDB" || true
  rm -f "$ENVF"
}
trap 'rc=$?; cleanup; exit $rc' EXIT

docker exec stagehand-postgres psql -U "$PGU" -d postgres -qc "DROP DATABASE IF EXISTS $DB WITH (FORCE)"
docker exec stagehand-postgres psql -U "$PGU" -d postgres -qc "CREATE DATABASE $DB"
docker exec stagehand-clickhouse clickhouse-client -q "CREATE DATABASE IF NOT EXISTS $CHDB"
[ "$(docker exec stagehand-redis redis-cli -n 11 dbsize)" = "0" ] || { echo "redis db 11 not empty"; exit 1; }

COMMON=(--network "$NET" --env-file "$ENVF"
  -e "DATABASE_URL=postgresql+psycopg2://$PGU:$PGP@postgres:5432/$DB"
  -e "REDIS_URL=redis://redis:6379/11" -e CLICKHOUSE_HOST=clickhouse -e CLICKHOUSE_PORT=8123
  -e "CLICKHOUSE_DATABASE=$CHDB" -e CLICKHOUSE_ENABLED=true -e TRACE_STORAGE=clickhouse
  -e MODEL_PROVIDER=mock -e APP_ENV=development --memory 512m --cpus 1)

docker run -d --name stagehand-rc-api "${COMMON[@]}" -p 127.0.0.1::8000 stagehand-api >/dev/null
PORT="$(docker port stagehand-rc-api 8000/tcp | head -1 | cut -d: -f2)"
for _ in $(seq 60); do curl -fs "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break; sleep 1; done
echo "api :$PORT"
for p in health health/db health/redis health/clickhouse; do printf '%s ' "/$p"; curl -fs "http://127.0.0.1:$PORT/$p"; echo; done
docker logs stagehand-rc-api 2>&1 | grep -E "Running upgrade .*0019|Applying" | tail -2

docker run -d --name stagehand-rc-worker "${COMMON[@]}" -e SHUTDOWN_GRACE_SECONDS=20 stagehand-worker >/dev/null
for _ in $(seq 60); do docker logs stagehand-rc-worker 2>&1 | grep -q "consuming stream" && break; sleep 1; done
docker logs stagehand-rc-worker 2>&1 | grep -E "started; consuming" | tail -1

python3 - "$PORT" <<'EOF'
import json, subprocess, sys, time, urllib.request
base = f"http://127.0.0.1:{sys.argv[1]}"
def http(m, p, b=None, t=""):
    r = urllib.request.Request(base + p, data=json.dumps(b).encode() if b is not None else None, method=m,
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {t}"} if t else {})})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.loads(resp.read() or b"null")
tok = http("POST", "/auth/signup", {"name": "rc", "email": "rc@example.com", "password": "container smoke check"})["access_token"]
g = {"nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
               {"id": "a", "type": "agent", "position": {"x": 1, "y": 0}, "config": {"prompt": "hi", "mockDelayMs": 4000}},
               {"id": "t", "type": "tool", "position": {"x": 2, "y": 0}, "config": {"toolName": "calculator", "expression": "6*7"}},
               {"id": "out", "type": "output", "position": {"x": 3, "y": 0}, "config": {}}],
     "edges": [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "a", "target": "t"},
               {"id": "3", "source": "t", "target": "out"}]}
wf = http("POST", "/workflows", {"name": "rc", "graph": g}, tok)
run = http("POST", f"/workflows/{wf['id']}/run", {"input": {"q": "x"}}, tok)
for _ in range(100):
    if http("GET", f"/runs/{run['id']}", t=tok)["status"] == "running": break
    time.sleep(0.1)
time.sleep(1)
t0 = time.time()
subprocess.run(["docker", "stop", "-t", "30", "stagehand-rc-worker"], check=True, capture_output=True)
stopped = time.time() - t0
code = subprocess.run(["docker", "inspect", "stagehand-rc-worker", "--format", "{{.State.ExitCode}}"],
                      capture_output=True, text=True).stdout.strip()
r = http("GET", f"/runs/{run['id']}", t=tok)
print(f"docker stop mid-run: worker exited {code} after {stopped:.1f}s; run {r['status']} attempt {r.get('attempt_count')}")
assert code == "0" and r["status"] == "completed" and r.get("attempt_count") == 1, r
time.sleep(1.5)  # batched trace flush happened before exit; allow ClickHouse to settle
ev = http("GET", f"/runs/{run['id']}/trace", t=tok)
events = ev if isinstance(ev, list) else ev.get("events", ev)
types = [e["event_type"] for e in events]
print(f"trace via API (ClickHouse): {len(types)} events; last={types[-1] if types else None}")
assert types and types[0] == "run_started" and types[-1] == "run_completed", types
EOF
echo "rows in ClickHouse $CHDB.trace_events: $(docker exec stagehand-clickhouse clickhouse-client -q "SELECT count() FROM $CHDB.trace_events")"
echo "container smoke passed"
