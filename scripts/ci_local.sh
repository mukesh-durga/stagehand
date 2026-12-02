#!/usr/bin/env bash
# Run the same checks as .github/workflows/ci.yml against the local stack
# (`docker compose up -d postgres redis clickhouse` first). Uses existing venvs.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> api"
cd "$ROOT/apps/api"
.venv/bin/ruff check app tests alembic benchmarks
.venv/bin/alembic upgrade head
.venv/bin/python -m pytest -q

echo "==> worker"
cd "$ROOT/apps/worker"
.venv/bin/ruff check worker tests evals demos benchmarks/infra_bench.py benchmarks/legacy_worker.py benchmarks/soak.py
.venv/bin/python -m pytest -q
.venv/bin/python benchmarks/infra_bench.py --profile smoke --out "${TMPDIR:-/tmp}/stagehand-bench-smoke"

echo "==> web"
cd "$ROOT/apps/web"
npm test
npm run build
npm run typecheck:e2e
if [[ "${E2E:-0}" == "1" ]]; then
  # Isolated stack (stagehand_e2e DB, Redis DB 13, ports 8012/5174); uses installed Chrome.
  npm run e2e:smoke
fi

echo "==> docker"
docker build -q -t stagehand-api "$ROOT/apps/api" >/dev/null
docker build -q -t stagehand-worker "$ROOT/apps/worker" >/dev/null
docker run --rm --entrypoint python stagehand-api -c \
  "from app.services.reconciliation_service import known_tool_names; assert known_tool_names()"

echo "all checks passed"
