#!/usr/bin/env bash
# Run the full Stagehand development stack on real local inference (Ollama).
#
#   scripts/dev_stack.sh start    # API, workers and web app, in the background
#   scripts/dev_stack.sh status   # health of every part
#   scripts/dev_stack.sh stop     # stop only the processes this script started
#
# It never starts, stops or restarts Docker: Postgres, Redis and ClickHouse
# must already be up (`make up`). It starts `ollama serve` only if Ollama is
# not answering, and never stops it.
#
# Ports are Stagehand-specific and can be overridden, so the stack does not
# collide with other local projects (port 8000 is often taken):
#   STAGEHAND_API_PORT (8010), STAGEHAND_WEB_PORT (5173), STAGEHAND_WORKERS (2)
# Models (all free, local): STAGEHAND_CHEAP_MODEL (qwen2.5:0.5b),
#   STAGEHAND_STRONG_MODEL (qwen2.5:3b), STAGEHAND_JUDGE_MODEL (llama3.2:3b).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_DIR="$ROOT/.run"
API_PORT="${STAGEHAND_API_PORT:-8010}"
WEB_PORT="${STAGEHAND_WEB_PORT:-5173}"
WORKERS="${STAGEHAND_WORKERS:-2}"
OLLAMA_URL="${OLLAMA_BASE_URL:-http://localhost:11434}"
CHEAP="${STAGEHAND_CHEAP_MODEL:-qwen2.5:0.5b}"
STRONG="${STAGEHAND_STRONG_MODEL:-qwen2.5:3b}"
JUDGE="${STAGEHAND_JUDGE_MODEL:-llama3.2:3b}"

mkdir -p "$RUN_DIR"

# Shared by the API (it reports them on GET /models) and the workers.
export MODEL_PROVIDER=ollama
export OLLAMA_BASE_URL="$OLLAMA_URL"
export CHEAP_MODEL_NAME="$CHEAP"
export STRONG_MODEL_NAME="$STRONG"
export DEFAULT_EVAL_MODEL_NAME="$JUDGE"
export JUDGE_MODEL="$JUDGE"
export FRONTEND_URL="http://localhost:$WEB_PORT"

alive() { [[ -f "$1" ]] && kill -0 "$(cat "$1")" 2>/dev/null; }

# Start a detached process: `exec` makes the recorded pid the process itself,
# and closing stdio keeps it from holding the caller's terminal or pipe.
launch() {  # name dir command...
  local name=$1 dir=$2; shift 2
  ( cd "$dir" && exec nohup "$@" >"$RUN_DIR/$name.log" 2>&1 ) </dev/null >/dev/null 2>&1 &
  echo $! >"$RUN_DIR/$name.pid"
}

port_free() { ! lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

wait_http() {  # url, seconds
  for _ in $(seq 1 "$2"); do
    curl -fsS -m 2 "$1" >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

start() {
  if ! curl -fsS -m 2 "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then
    echo "==> starting ollama serve"
    ( exec nohup ollama serve >"$RUN_DIR/ollama.log" 2>&1 ) </dev/null >/dev/null 2>&1 &
    wait_http "$OLLAMA_URL/api/tags" 20 || { echo "Ollama did not start"; exit 1; }
  fi
  for m in "$CHEAP" "$STRONG" "$JUDGE"; do
    curl -fsS "$OLLAMA_URL/api/tags" | grep -q "\"$m\"" \
      || echo "warning: model $m is not installed (ollama pull $m)"
  done

  if alive "$RUN_DIR/api.pid"; then
    echo "==> API already running (pid $(cat "$RUN_DIR/api.pid"))"
  else
    port_free "$API_PORT" || { echo "port $API_PORT is in use; set STAGEHAND_API_PORT"; exit 1; }
    echo "==> API on :$API_PORT"
    (cd "$ROOT/apps/api" && .venv/bin/alembic upgrade head >"$RUN_DIR/migrate.log" 2>&1)
    launch api "$ROOT/apps/api" .venv/bin/uvicorn app.main:app --port "$API_PORT"
    wait_http "http://localhost:$API_PORT/health" 30 || { echo "API did not start; see $RUN_DIR/api.log"; exit 1; }
  fi

  for i in $(seq 1 "$WORKERS"); do
    if alive "$RUN_DIR/worker-$i.pid"; then
      echo "==> worker $i already running"
      continue
    fi
    echo "==> worker $i"
    launch "worker-$i" "$ROOT/apps/worker" .venv/bin/python -m worker.main
  done

  if alive "$RUN_DIR/web.pid"; then
    echo "==> web already running"
  else
    port_free "$WEB_PORT" || { echo "port $WEB_PORT is in use; set STAGEHAND_WEB_PORT"; exit 1; }
    echo "==> web on :$WEB_PORT"
    VITE_API_BASE_URL="http://localhost:$API_PORT" \
      launch web "$ROOT/apps/web" node_modules/.bin/vite --port "$WEB_PORT" --strictPort
    wait_http "http://localhost:$WEB_PORT" 30 || { echo "web did not start; see $RUN_DIR/web.log"; exit 1; }
  fi
  status
}

stop() {
  for f in "$RUN_DIR"/web.pid "$RUN_DIR"/worker-*.pid "$RUN_DIR"/api.pid; do
    [[ -f "$f" ]] || continue
    if alive "$f"; then
      # Workers drain on SIGTERM (SHUTDOWN_GRACE_SECONDS).
      kill "$(cat "$f")" 2>/dev/null || true
      echo "stopped $(basename "$f" .pid)"
    fi
    rm -f "$f"
  done
}

status() {
  local api="http://localhost:$API_PORT"
  printf '%-10s %s\n' ollama "$(curl -fsS -m 2 "$OLLAMA_URL/api/version" 2>/dev/null || echo down)"
  for p in health health/db health/redis health/clickhouse; do
    printf '%-10s %s\n' "/$p" "$(curl -sS -m 3 "$api/$p" 2>/dev/null || echo down)"
  done
  for f in "$RUN_DIR"/worker-*.pid; do
    [[ -f "$f" ]] || continue
    printf '%-10s %s\n' "$(basename "$f" .pid)" "$(alive "$f" && echo "running (pid $(cat "$f"))" || echo stopped)"
  done
  printf '%-10s %s\n' web "$(curl -fsS -m 2 -o /dev/null -w '%{http_code}' "http://localhost:$WEB_PORT" 2>/dev/null || echo down)"
  echo
  echo "App: http://localhost:$WEB_PORT    API: $api    logs: $RUN_DIR"
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  *) echo "usage: $0 start|stop|status"; exit 2 ;;
esac
