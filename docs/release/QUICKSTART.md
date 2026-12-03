# Local quick start

From a clean checkout to a run you can watch live, with no API keys and no
paid services. It takes about 10 minutes, mostly dependency installs.

This is the path `scripts/clean_install_check.sh` follows: install, test, start,
check health and recovery. That check passed on this release.

## Requirements

- Docker (Docker Desktop, or Colima with about 3 GB of memory)
- Python 3.11 or newer (3.12 is used in testing)
- Node 20 or newer

## 1. Infrastructure

```bash
cp .env.example .env        # or: make env
make up                     # Postgres, Redis, ClickHouse (docker compose)
make health                 # expect: accepting connections / PONG / Ok.
```

If port 5432 is taken, set `POSTGRES_PORT` in `.env` (for example 5435).

## 2. API (terminal 1)

```bash
cd apps/api
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --port 8000
```

Check with `curl localhost:8000/health/db`. The expected reply is
`{"status":"ok","database":"connected"}`.

## 3. Worker (terminal 2)

```bash
cd apps/worker
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m worker.main
```

It is ready when it logs `consuming stream stream:workflow_runs`. Ctrl-C
drains gracefully: in-flight runs finish within `SHUTDOWN_GRACE_SECONDS` or
are handed off.

## 4. Web app (terminal 3)

```bash
cd apps/web
cp .env.example .env
npm ci
npm run dev                 # http://localhost:5173
```

## 5. First run

1. Open http://localhost:5173 and **sign up**. Any email works; nothing is
   sent.
2. **Templates →** clone *Basic Agent*. It opens in the builder.
3. Click **Run**. Node states and the trace stream in live. **Open run
   details** shows the timeline, tokens, cost and latency, and why the run
   ended as it did.
4. Optional: **Replay** the run, then compare the two with **Diff**.
5. **Demos** (`/demos`) has four demonstrations: incident triage,
   distributed crash recovery, adaptive model routing and runtime
   governance. Each says what it shows. The crash-recovery one is a dated
   recording, because the browser cannot kill a worker; it gives the command
   that reproduces it on isolated workers.
6. **Routing** (`/routing`) shows the configured models (`GET /models`), the
   measured policy comparison and a UCB explainer, which is a simulation in
   the browser.

The model is the deterministic mock provider, so the outputs are canned
text. Press `Ctrl/⌘ K` anywhere for the command palette, and `?` in the
builder for its shortcuts.

## One command for the whole stack on local models

Once steps 1–4 have installed everything, run:

```bash
scripts/dev_stack.sh start     # API :8010, 2 workers on Ollama, web :5173 (starts `ollama serve` if needed)
scripts/dev_stack.sh status
scripts/dev_stack.sh stop      # stops only what it started; never Docker or Ollama
```

It uses ports 8010 and 5173, so it does not collide with other local
projects on 8000. Override them with `STAGEHAND_API_PORT` and
`STAGEHAND_WEB_PORT`, and the models with `STAGEHAND_CHEAP_MODEL`,
`STAGEHAND_STRONG_MODEL` and `STAGEHAND_JUDGE_MODEL`.

## Optional: real local models (free)

```bash
brew install ollama && ollama serve &
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:3b
```

Then set these in `.env` and restart the worker:

```
MODEL_PROVIDER=ollama
CHEAP_MODEL_NAME=qwen2.5:0.5b
STRONG_MODEL_NAME=qwen2.5:3b
```

## Optional: the integration demo

`apps/worker/demos/enterprise_demo.py` runs against a local **mock**
helpdesk, docstore and knowledge base. It covers connectors, a signed
webhook and a deadline-guarded lookup. See
[docs/integrations.md](../integrations.md).

## Running the tests

```bash
scripts/ci_local.sh         # lint, API, worker, web, infra smoke (E2E=1 adds the browser suite)
```

## Stopping

```bash
make down                   # keep data
make nuke                   # delete Stagehand's data volumes (only Stagehand's)
```
