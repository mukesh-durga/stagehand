# Stagehand

**A distributed multimodal AI agent runtime: durable execution, execution
tracing and adaptive model routing for workflows that read documents, images
and speech, on free local models or your own provider key.**

Teams that put multi-step LLM agents into production hit the same problems:

- a run dies halfway, and nobody knows what already happened;
- a retry creates a second ticket or a second email;
- a loop burns through the budget;
- nobody can tell which step or which model made an answer wrong or slow.

Stagehand lets you design these workflows on a canvas. It runs them on
distributed workers that survive crashes without repeating side effects. It
records every step so a run can be inspected, replayed and compared. And it
learns, per step, when a smaller model is good enough.

## What it does

| Capability | How | Details |
|---|---|---|
| Durable execution | Redis Streams consumer group + Postgres leases with fencing tokens + per-step checkpoints + transactional outbox | [durable-execution.md](docs/durable-execution.md) |
| Safe side effects | Tool receipts keyed by logical invocation; exactly-once for transactional targets; human reconciliation when an outcome is unknown | [tool-idempotency.md](docs/tool-idempotency.md) |
| Budget governance | Worst-case reservation before every model call, reconciled to actual usage; shared across retries, fallbacks and parallel branches | [budgets.md](docs/budgets.md) |
| Parallel DAG scheduling | Dependency-aware, bounded concurrency, fail-fast cancellation, deadlines, admission control (HTTP 429), provider rate-limit handling | [scheduling.md](docs/scheduling.md) |
| Conditional routing | Router nodes with a validated JSON condition language; skip propagation; checkpointed decisions | [router.md](docs/router.md) |
| Adaptive model routing | UCB1 per workflow step, rewarded by reference-based evaluations; evaluated on real local models | [evals.md](docs/evals.md) |
| Observability | Live trace over WebSocket (resumable, de-duplicated, gap-reporting; [live-tracing.md](docs/live-tracing.md)), run explanations and execution summary, batched trace history (ClickHouse or Postgres), Prometheus metrics, ops dashboard, runbooks | [observability.md](docs/observability.md) |
| Multimodal steps | Vision (qwen2.5vl:3b), documents (native, OCR or vision, with page evidence), speech-to-text (whisper.cpp; transcription only), retrieval with citations (nomic-embed-text); capability-verified model selection, never a silent text fallback | [multimodal/README.md](docs/multimodal/README.md), [workflows/multimodal.md](docs/workflows/multimodal.md) |
| Free tier, own keys, self-host | Daily quotas with atomic reservations (429 with reset time and options); sealed personal provider keys the API cannot read; resource modes free_only / byok_only / auto; Docker Compose self-hosting | [quotas.md](docs/multimodal/quotas.md), [multimodal/security.md](docs/multimodal/security.md), [deployment/free-tier.md](docs/deployment/free-tier.md) |
| Multi-tenancy & hardening | Ownership on every resource (404 for foreign ids), rate limits, size limits, secret redaction | [security.md](docs/security.md) |

Architecture, diagrams and trade-offs: [docs/architecture.md](docs/architecture.md).
Reference workflows, executed for real: [docs/workflows/](docs/workflows/).

### Screenshots

These are actual screens of the app running locally (captured by the
browser tests).

| | |
|---|---|
| ![Builder with a live run](docs/release/screenshots/05-builder-live-run.jpg) | ![Run debugger](docs/release/screenshots/06-run-debugger-graph.jpg) |
| Builder: a run streaming onto the canvas | Run debugger: graph, node timeline and trace |
| ![Document step with page evidence](docs/release/screenshots/multimodal-run-document-event.jpg) | ![Files](docs/release/screenshots/multimodal-files.jpg) |
| A document step's trace on a real run | Uploaded files: previews, limits, retention |
| ![Transcript on a real local model](docs/release/screenshots/real-transcript.jpg) | ![Adaptive routing](docs/release/screenshots/09-routing.jpg) |
| Speech transcript (whisper.cpp, local) | Adaptive routing statistics |
| ![Models and providers](docs/release/screenshots/multimodal-providers.jpg) | ![Usage and quota](docs/release/screenshots/multimodal-usage.jpg) |
| Models and providers: hosted models, your own keys, self-hosting | Usage: today's free quota and who pays for what |

## Run it

| Goal | Where |
|---|---|
| Local install (Docker for Postgres, Redis and ClickHouse; Python; Node) | [Local setup](#local-setup) below |
| Real local models (Ollama, Tesseract, whisper.cpp; all free) | `scripts/dev_stack.sh start` and [release/REAL_INFERENCE.md](docs/release/REAL_INFERENCE.md); the hosted model set is `qwen2.5:0.5b`, `qwen2.5:3b`, `qwen2.5vl:3b`, `nomic-embed-text` |
| Use your own provider key (BYOK) | Models and providers page in the app; keys are sealed with a public key the API cannot open: [multimodal/security.md](docs/multimodal/security.md) |
| Free-tier quotas and what happens when they run out | [multimodal/quotas.md](docs/multimodal/quotas.md) |
| Self-host everything | [deployment/self-hosting.md](docs/deployment/self-hosting.md) |
| One small ARM64 VM (Oracle Always Free target) | [deployment/cloud.md](docs/deployment/cloud.md), `docker-compose.cloud.yml`; **prepared, not deployed** |
| ClickHouse trace analytics, retention and outage behaviour | [clickhouse-stability.md](docs/clickhouse-stability.md), [observability.md](docs/observability.md) |
| Demonstration workflows | the Demos page, [docs/workflows/](docs/workflows/), `apps/worker/demos/` |
| Browser tests by category (mock, fault injection, real models, multimodal) | [e2e.md](docs/e2e.md) |

## Measured results

Everything below was measured locally on an Apple M3 Pro. There is no
production or customer data; full methodology and caveats are in
[experiments.md](docs/experiments.md).

- **Crash recovery.** One of 4 workers was SIGKILLed mid-run, 3 repetitions:
  - **120/120 runs completed with 0 duplicate tickets**;
  - the pre-upgrade worker completed 117/120, leaving one run stuck per kill.
- **Branch parallelism:** **3.3× throughput** for 4 independent branches
  (mock latency).
- **Adaptive routing on real local models** (qwen2.5 0.5B vs 3B on Ollama):
  - **offline replay** (82 held-out tasks, 30 orderings): the production
    UCB1 policy kept **95% of the 3B model's quality at 26% lower mean
    latency**, but its **reward was lower** than always-strong (0.794 vs
    0.817);
  - **online** (80 steps, real inference, 3 seeds): **no learning policy
    beat always-strong on reward**. Always-strong scored 0.844; the best
    learner, a sliding window, scored 0.826. The c=0.5 learners were 27–34%
    faster.

  [routing.md](docs/routing.md) has the full tables. The `/routing` page
  shows the same numbers, generated from the result files.
- **Admission control:** 80 concurrent requests at capacity 20 → **20
  admitted, 60 × 429, 0 over-admitted**.
- **The cost of durability:** **9.5% (1 worker) to 14% (4 workers) lower
  throughput** than the original non-durable worker in Program I. Phase 21 then
  profiled it and removed redundant round trips: **8.9% / 6.4%** (median of 9
  repetitions, [performance.md](docs/performance.md)). Reported, not hidden.
- **Sustained load (Phase 24, one laptop, mock inference):**
  - 10 minutes at 17 runs/s: 10,422 runs, all completed, p99 queue wait 45 ms;
  - run creation saturates near 155 runs/s per API process;
  - 9 worker kills plus 525 duplicate deliveries under load left 5,125/5,125
    runs terminal, with one ticket per side-effect run.
  
  Details: [scalability.md](docs/scalability.md).
- **Queue lanes (Phase 28).** Mixed workload at saturation, 2 alternating A/B
  pairs:
  - short-run p99 queue wait **25–26 s → 3–4 s**;
  - throughput **+17–21%**;
  - long runs' p99 queue wait +7–34% (the stated cost).

  A first round-robin design made things worse and was replaced; both are
  in [scalability.md](docs/scalability.md#phase-28-queue-lanes-the-request-gate-and-the-admission-lock).

- **Multimodal pipeline on real local models** (synthetic test data with
  exact references, this laptop):
  - OCR character error rate 0.0028;
  - speech word error rate 0.02 (re-measured on 2026-12-03 on
    redistributable clips from a public-domain-trained voice;
    [speech-fixtures.md](docs/release/speech-fixtures.md));
  - retrieval hit@1 1.0 (9 queries);
  - vision questions 5/6;
  - invoice fields 24/24 per mode with page evidence, none fabricated.

  The data is synthetic and clean, so this shows the pipeline works; it does
  not predict accuracy on real scans or recordings
  ([multimodal/README.md](docs/multimodal/README.md)).

## Security boundaries

- **Tenancy.** Every resource is owner-scoped (foreign ids answer 404).
  Sessions use a short-lived bearer token plus an HttpOnly refresh cookie,
  CSRF and Origin checks. There is a strict Content-Security-Policy.
- **Provider keys.** Keys are sealed per user and bound to provider and
  endpoint. They are redacted from traces and logs, and never sent to the
  browser after saving.
- **Uploaded content is data.** Files are checked by content and capped by
  size, pages and duration. Their text reaches models inside an "untrusted
  content" fence. Tools with side effects are refused on uploaded content
  unless a workflow opts in. Processors run as time- and memory-limited
  subprocesses.
- **Spending.** Per-user and global daily quotas are reserved atomically.
  There are per-run budgets, and platform-paid inference is off by default.
- **Public access.** Sign-up can be invite-only with a user cap. Only the
  reverse proxy is exposed in the cloud profile.
- **What is missing:** an independent penetration test, MFA and email
  verification, and plugin sandboxing.

  Details: [security.md](docs/security.md).

## Limitations

- **Small-scale measurements.** One machine, mock latency for the infrastructure
  benchmarks, small evaluation sets.
- **CI** runs on GitHub (`.github/workflows/ci.yml`, 8 jobs) on x86-64 and
  natively on ARM64 (free `ubuntu-24.04-arm` runner): test suites, image
  builds and a rehearsal of the cloud stack
  ([deployment-validation.md](docs/release/deployment-validation.md)).
- **Deployment.** The public site (https://stagehand-omega.vercel.app) still
  runs an older mock-AI demo build. The real-model cloud profile is prepared
  but not deployed ([upgrade-runbook.md](docs/deployment/upgrade-runbook.md)).
  Both images and the whole cloud stack ran on a native ARM64 CI runner
  without models. Real inference on the target VM, and its CPU-only
  latency and memory, are unmeasured.
- **Shared development machine.** Benchmarks ran on a busy laptop. The
  processor memory limit is enforced on Linux only; it is tested in CI
  (x86-64 and ARM64), not by the macOS test run.
- **Speech test audio is synthetic.** Every clip comes from one Piper voice
  (public-domain LJ Speech recordings), so the speech figures say nothing
  about accents, several speakers, phone lines or noise.
- **External providers.** The OpenAI, Anthropic and Gemini adapters are
  tested against local emulators only; no request has been made to those
  services. The OpenAI-compatible path was verified live against a local
  Ollama `/v1` endpoint.
- **Not independently security-audited.** The release candidate review lists
  what remains:
  - [release-readiness.md](docs/release-readiness.md);
  - [benchmark limitations](docs/release/benchmark-limitations.md).
- **Integrations** are demonstrated against local mock systems only.

## Original stack overview

| Layer | Tech |
|---|---|
| Frontend | React + TypeScript + Vite + React Flow + Zustand + Tailwind + shadcn/ui |
| Backend API | FastAPI + Pydantic + SQLAlchemy |
| Worker | Python processes running a custom orchestration engine |
| Realtime | FastAPI WebSockets + Redis |
| Product data | PostgreSQL |
| Trace analytics | ClickHouse (Postgres fallback) |
| Queue / streams | Redis Streams |
| Local models | Ollama (optional; a mock provider needs no keys) |

- Product definition and build plan: [`STAGEHAND_PROJECT.md`](./STAGEHAND_PROJECT.md)
- Coding rules: [`CLAUDE.md`](./CLAUDE.md)
- Upgrade tracker: [`docs/upgrade/PROGRESS.md`](./docs/upgrade/PROGRESS.md)

## Repository structure

```
stagehand/
├── STAGEHAND_PROJECT.md   # full product/architecture/build plan
├── CLAUDE.md              # coding rules & milestone instructions
├── README.md
├── .env.example
├── .gitignore
├── docker-compose.yml     # postgres, redis, clickhouse (local dev)
├── render.yaml            # Render Blueprint (free hosted demo: API only)
├── Makefile               # convenience commands
├── scripts/               # deploy_api.sh, start_worker.sh
├── apps/
│   ├── web/               # frontend (Vite/React) + vercel.json
│   ├── api/               # FastAPI backend + Dockerfile
│   └── worker/            # worker engine + Dockerfile
├── infra/
│   ├── clickhouse/        # schema.sql (trace_events)
│   ├── postgres/          # init.sql (extensions bootstrap)
│   └── docker/            # reserved for additional Dockerfiles
└── docs/                  # architecture, api, database, deployment, experiments
```

## Prerequisites

- Docker + Docker Compose
- Node.js 20+ (frontend, later milestones)
- Python 3.11+ (backend/worker)

> **Note on Postgres port:** If you already run a local Postgres on `5432`, it will
> shadow the Docker container (which binds the wildcard address). Set
> `POSTGRES_PORT=5433` in your `.env`; Compose maps host `5433 -> container 5432`
> and the API reads the same value.

## Local setup

1. **Clone the repo** and enter it.

2. **Create your env file** from the template:

   ```bash
   make env
   # or: cp .env.example .env
   ```

3. **Start infrastructure services** (Postgres, Redis, ClickHouse):

   ```bash
   make up
   # or: docker compose up -d postgres redis clickhouse
   ```

4. **Verify the services are healthy:**

   ```bash
   make health
   ```

   Expected output:
   - Postgres: `... accepting connections`
   - Redis: `PONG`
   - ClickHouse: `Ok.`

5. **Stop services** when done:

   ```bash
   make down          # stop, keep data
   make nuke          # stop and delete all data volumes
   ```

## Useful Make commands

Run `make help` to list all commands. Highlights:

| Command | Description |
|---|---|
| `make env` | Create `.env` from `.env.example` if missing |
| `make up` | Start Postgres, Redis, ClickHouse |
| `make down` | Stop services (keep data) |
| `make ps` | Show running services |
| `make logs` | Tail service logs |
| `make health` | Check all three services respond |
| `make nuke` | Stop services and delete data volumes |

## Backend API (apps/api)

FastAPI backend foundation (Milestone 1). Requires Python 3.11+.

```bash
cd apps/api
python3.12 -m venv .venv          # use a 3.11+ interpreter
.venv/bin/pip install -e ".[dev]"

# Apply database migrations (Postgres must be running)
.venv/bin/alembic upgrade head

# Run the API
.venv/bin/uvicorn app.main:app --reload --port 8000

# Run tests
.venv/bin/pytest -v

# Operator commands (roles are not changeable over HTTP)
.venv/bin/python -m app.cli set-role you@example.com admin
.venv/bin/python -m app.cli revoke-sessions you@example.com
```

Authentication (details in [docs/security.md](docs/security.md)):
- Sign-in returns a 15-minute access token, which the web app keeps in memory.
- The refresh token is an HttpOnly cookie; it rotates on use and is revoked
  if replayed.
- Every request checks the session, so sign-out takes effect immediately.
- Queue and worker health and `/metrics` (in production) require the `admin`
  role.

Endpoints:

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness — always ok if the process is up (use as cloud health check) |
| GET | `/health/db` | Readiness — checks PostgreSQL connectivity |
| GET | `/health/redis` | Readiness — checks Redis connectivity |
| GET | `/health/clickhouse` | Readiness — checks ClickHouse connectivity |
| POST | `/auth/signup`, `/auth/signin` | Create a session: access token in the body, refresh cookie set |
| POST | `/auth/refresh` | Rotate the refresh cookie (needs `X-CSRF-Token`) → new access token |
| POST | `/auth/logout`, `/auth/logout-all` | Revoke this session / all of the caller's sessions |
| GET / DELETE | `/auth/sessions`, `/auth/sessions/{id}` | List / revoke the caller's sessions |
| POST | `/workflows` | Create workflow + version 1 |
| GET | `/workflows` | List workflows (with current version) |
| GET | `/workflows/{id}` | Get workflow with current graph |
| PUT | `/workflows/{id}` | Update name/description; new graph creates a version |
| DELETE | `/workflows/{id}` | Delete workflow and its versions |
| GET | `/workflows/{id}/versions` | List versions ordered by number |
| POST | `/workflows/{id}/run` | Create a queued run + enqueue Redis job → `run_id` |
| GET | `/runs` | List recent runs (optional `?workflow_id=`) |
| GET | `/runs/{run_id}` | Get a run by id |
| POST | `/runs/{run_id}/replay` | Re-run with the original version + input; links `replay_of_run_id` |
| GET | `/runs/{run_id}/replays` | Runs that are replays of this run |
| GET | `/runs/{run_id}/diff/{other_run_id}` | Compare two runs (summary, node/event/output diffs) |
| POST | `/runs/{run_id}/eval` | Score a run with evaluators; stores `eval_results` |
| GET | `/runs/{run_id}/evals` | Eval results for a run (newest first) |
| GET | `/routing/stats` | Adaptive-routing (UCB) stats, optionally filtered |
| GET | `/routing/stats/{route_key}` | Routing stats for one route key |
| POST | `/routing/stats/reset` | Dev helper: clear all routing stats |
| GET | `/templates` | List public workflow templates |
| GET | `/templates/{slug}` | Get one template |
| POST | `/templates/{slug}/clone` | Clone a template into a new editable workflow |
| GET | `/usage/events` | Recent usage events (optional `run_id`/`workflow_id`/`event_type`) |
| GET | `/usage/summary` | Aggregate usage (runs, calls, tokens, cost breakdowns) |
| POST | `/usage/backfill` | Idempotently record usage for completed runs |
| GET | `/billing/status` | Billing mode (`mock` / `stripe_test`) |
| POST | `/billing/create-checkout-session` | Test/mock checkout (never a real charge) |
| GET | `/runs/{run_id}/trace` | Trace events for a run (from ClickHouse), ordered by time |
| WS | `/ws/runs/{run_id}` | Live trace stream (replays + streams `run:{run_id}:events`) |

## Frontend (apps/web)

React + TypeScript + Vite + Tailwind + Zustand + React Router + React Flow. Node 20+.

```bash
cd apps/web
cp .env.example .env          # sets VITE_API_BASE_URL=http://localhost:8000
npm install
npm run dev                   # http://localhost:5173
npm run typecheck             # tsc --noEmit
npm test                      # unit tests (vitest)
npm run build                 # production build to dist/ (code-split, strict CSP)
npm run e2e                   # browser suite against an isolated stack (docs/e2e.md)
```

| Route | What it is |
|---|---|
| `/` | Landing page; animated run illustration, measured results |
| `/dashboard` | Command center: KPIs, executions, health, queue (admin), models, routing, outcomes |
| `/workflows`, `/workflows/:id/builder` | Builder: palette with drag and drop, live node states, versions, shortcuts (`?`), Run/Stop |
| `/runs/:runId` | Run debugger: story, execution graph, timeline, model/tool calls, budget, recovery, I/O, evals |
| `/runs/:a/diff/:b` | Run comparison, node by node |
| `/routing` | Providers and models, measured policy comparison, UCB explainer (simulation), live routing store |
| `/demos` | Guided demonstrations: four on the runtime (triage, crash recovery, adaptive routing, governance) and five multimodal ones with dated recordings (documents, visual triage, audio, cross-modal, hosted models to your own key); no paid provider needed |
| `/templates`, `/usage`, `/settings`, `/ops` (admin) | Template gallery, usage and test-mode billing, sessions, operations |
| `/design-system` | Tokens, components and states (`docs/design-system.md`) |

Start the API and at least one worker (`python -m worker.main`) for runs to
execute. Screenshots of every page at three sizes: [docs/design-review/after/](docs/design-review/after/);
how the interface was designed and checked: [docs/design-review/](docs/design-review/README.md).
The multimodal and own-key screens, before and after their refinement:
[docs/design-review/multimodal-refinement/](docs/design-review/multimodal-refinement/README.md).
A guided tour: [docs/demo-walkthrough.md](docs/demo-walkthrough.md).

## Worker (apps/worker)

Consumes run jobs from the Redis stream `stream:workflow_runs` (consumer group
`stagehand-workers`). For each run it takes a fenced lease in Postgres, loads the
pinned workflow version, validates the graph and executes the DAG in parallel with
per-run budgets and step checkpoints. A run whose worker dies is resumed by another
worker; see [docs/durable-execution.md](docs/durable-execution.md). Requires Python 3.11+.

```bash
cd apps/worker
python3.12 -m venv .venv          # use a 3.11+ interpreter
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m worker.main   # start consuming (blocks)
.venv/bin/pytest -v               # run tests
```

End-to-end: save a workflow → `POST /workflows/{id}/run` (status `queued`) → start
the worker → run becomes `completed` and `GET /runs/{run_id}` returns `output`.

During execution the worker emits trace events (`run_started`, `node_started`,
`node_completed`/`node_failed`, `run_completed`/`run_failed`, plus `model_called`/
`model_completed` for agent nodes and `tool_called`/`tool_completed`/`tool_failed`
for tool nodes). Each event is pushed to a Redis list `run:{run_id}:events` (for
live streaming) and inserted into the ClickHouse `trace_events` table.

**Agent nodes** call a model provider (default: a deterministic `MockModelProvider`,
so no API keys are required locally; set `OPENAI_API_KEY` + `CHEAP_MODEL_NAME`/
`STRONG_MODEL_NAME` to use OpenAI). **Tool nodes** run safe registered tools
(`calculator` — AST-based arithmetic, no `eval`; `mock_search` — deterministic
results). Set a tool node's `Tool name` and its `Expression`/`Query` in the config
panel.

An agent node's `modelPolicy` selects the model: `cheap`/`strong` use the configured
model directly; **`adaptive`** uses a **UCB bandit** (`worker/ai/ucb_router.py`) that
picks between the cheap and strong models per route (`workflow:version:node`),
emitting a `routing_decision` trace event. When a run is evaluated, its reward
(`0.7·quality + 0.2·latency + 0.1·cost`) updates `model_routing_stats` (once per run).
The `/routing` page shows per-model pulls, average reward, latency, cost, and quality.

Model and tool calls are wrapped in a `RetryManager` (per-node `maxRetries`,
`timeoutMs`, exponential backoff). On failure the worker emits `retry_scheduled`
before each retry; if an agent's retries are exhausted and a `fallbackModel` is
set, it emits `fallback_used` and tries the fallback. To exercise this locally,
an agent node's config panel exposes mock-only triggers (**Fail first N calls**,
**Force mock failure**) and a **Fallback model** selector. Fetch a run's trace via
`GET /runs/{run_id}/trace`. Trace persistence is best-effort — a Redis/ClickHouse
outage logs a warning but never fails the run.

> Only run **one** worker at a time locally. A stale `python -m worker.main` left
> running keeps consuming jobs with its old in-memory code — stop old workers
> (`pkill -f worker.main`) before starting a new one after code changes.

## Service ports (defaults)

| Service | Port | Notes |
|---|---|---|
| PostgreSQL | 5432 (set `POSTGRES_PORT` if another local Postgres uses it) | |
| Redis | 6379 | |
| ClickHouse | 8123 (HTTP), 9000 (native) | |

## Testing, CI and benchmarks

| What | Command (from repo root unless noted) |
|---|---|
| Everything CI runs, locally | `./scripts/ci_local.sh` (needs `make up`) |
| API tests (incl. security, migrations round-trip on a scratch DB) | `cd apps/api && .venv/bin/python -m pytest -q` |
| Worker tests (unit + durable/idempotency/scheduler on real Redis/Postgres) | `cd apps/worker && .venv/bin/python -m pytest -q` |
| Frontend unit tests / build | `cd apps/web && npm test && npm run build` |
| Browser end-to-end tests (isolated stack, installed Chrome) | `cd apps/web && npm run e2e` (CI subset: `npm run e2e:smoke`; see [docs/e2e.md](docs/e2e.md)) |
| Connector demo: two customers, mock enterprise systems, webhooks (real processes) | `cd apps/worker && .venv/bin/python demos/enterprise_demo.py` (see [docs/integrations.md](docs/integrations.md)) |
| Sustained-load / saturation experiments (isolated scratch Postgres) | `cd apps/worker && .venv/bin/python benchmarks/soak.py --list` (see [docs/scalability.md](docs/scalability.md)) |
| Infra benchmark smoke / full matrix | `cd apps/worker && .venv/bin/python benchmarks/infra_bench.py --profile smoke` (`--profile full` ≈ 15 min) |
| Local-model routing evaluation (Ollama) | see [docs/experiments.md](docs/experiments.md#local-model-routing-evaluation-real-inference) |
| Query plans on a seeded 50k-run dataset | `cd apps/api && .venv/bin/python benchmarks/query_plans.py --label check` |
| Where a durable run's time goes (in-process profile) | `cd apps/worker && .venv/bin/python benchmarks/durability_profile.py --runs 40 --latency-ms 20` |
| Frontend trace-scale audit (20k / 100k events) | `cd apps/web && npx vite-node scripts/trace-scale.tsx --out benchmarks/results/trace_scale.json` |

Run one worker test suite at a time per database. Some tests sweep or consume
every due run in the shared database, so two concurrent suites can pick up
each other's runs and fail spuriously.

CI: `.github/workflows/ci.yml` (lint, tests with Postgres/Redis/ClickHouse
service containers, migration round-trip, benchmark smoke, web tests + build,
`pip-audit` / `npm audit`, Docker image build + packaged-data check, and on a
native ARM64 runner: both suites with Tesseract/whisper.cpp/ClickHouse plus
`scripts/release/cloud_stack_rehearsal.py` against the cloud compose stack).

### Whole stack in containers

```bash
docker compose --profile app up -d --build   # infra + api (runs migrations) + worker
docker compose --profile app stop api worker  # graceful: the worker drains on SIGTERM
```

The API listens on :8000; the worker reaches Ollama on the host via
`host.docker.internal` when `MODEL_PROVIDER=ollama`.

### Local models (optional, free)

```bash
brew install ollama && ollama serve &
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:3b
# .env: MODEL_PROVIDER=ollama  CHEAP_MODEL_NAME=qwen2.5:0.5b  STRONG_MODEL_NAME=qwen2.5:3b
```

Without these settings the deterministic mock provider is used (no keys needed).

> Port note: if another local Postgres already uses 5432/5433, set
> `POSTGRES_PORT` in `.env` (this checkout uses 5435).

## Production deployment

**Current plan (Phase 60/66):** the whole backend on one Always Free ARM64 VM
(API, worker, Postgres, Redis, ClickHouse, Ollama, Tesseract, whisper.cpp
behind Caddy), with the existing Vercel project in front through a same-origin
`/api` rewrite. See [deployment/cloud.md](docs/deployment/cloud.md) and
[deployment/upgrade-runbook.md](docs/deployment/upgrade-runbook.md).
Expected cost is $0. Nothing has been provisioned.

The earlier multi-provider reference topology (still valid, not free with
real models):

| Component | Host |
|---|---|
| Frontend | Vercel (`apps/web`, Vite static build) |
| API | Render (`apps/api/Dockerfile`, web service) |
| Worker | Render (`apps/worker/Dockerfile`, background worker) |
| PostgreSQL | Neon / Supabase (`DATABASE_URL`) |
| Redis | Upstash (`REDIS_URL`) |
| ClickHouse | ClickHouse Cloud (`CLICKHOUSE_*`, `CLICKHOUSE_SECURE=true`) |

- The [`render.yaml`](./render.yaml) Blueprint deploys the **free hosted demo**
  (API only, no worker, no ClickHouse). The full-stack topology above (with worker
  + ClickHouse) is a manual Render/Railway/Fly setup — see
  [`docs/deployment.md`](./docs/deployment.md). All use the same Dockerfiles.
- Frontend deploy config in [`apps/web/vercel.json`](./apps/web/vercel.json).
- Manual deploy helpers: [`scripts/deploy_api.sh`](./scripts/deploy_api.sh)
  (installs deps → `alembic upgrade head` → uvicorn) and
  [`scripts/start_worker.sh`](./scripts/start_worker.sh).
- Cloud health check path is `/health`; DB/Redis/ClickHouse readiness at
  `/health/db`, `/health/redis`, `/health/clickhouse`.

**Full step-by-step guide, env-var tables, smoke test, and troubleshooting:
[`docs/deployment.md`](./docs/deployment.md).** No secrets are committed — every
cloud secret is set in the provider dashboard (`.env` is git-ignored;
`.env.example` holds placeholders only).

### Free Hosted Demo Mode (no-cost)

Set `DEPLOYMENT_MODE=hosted_demo` to run a public demo entirely on free tiers —
**no paid ClickHouse and no always-on worker.** In this mode ClickHouse is disabled
(traces are stored in PostgreSQL via `trace_events_pg`), the separate worker is not
needed (the API executes short, mock-only runs in a background task), and AI/billing
are mock. `/health/clickhouse` returns `disabled` (never failing a deploy health
check). Local full-stack mode (Docker Compose + worker + ClickHouse) is unchanged.
The flags `CLICKHOUSE_ENABLED` / `WORKER_ENABLED` / `HOSTED_DEMO_EXECUTION` /
`TRACE_STORAGE` default from `DEPLOYMENT_MODE` and can be overridden individually.
See [Free Hosted Demo Mode](./docs/deployment.md#h-free-hosted-demo-mode-no-cost-linkedin-demo).

## Build status

This project is built milestone-by-milestone (see `CLAUDE.md`).

- [x] **Milestone 0** — Repo setup, Docker Compose, README
- [x] **Milestone 1** — Backend foundation (FastAPI, health endpoint, Postgres, Alembic, tests)
- [x] **Milestone 2** — Workflow CRUD (models, versions, endpoints, graph validation, tests)
- [x] **Milestone 3** — Frontend foundation (Vite, Tailwind, routing, API client, Zustand, health check)
- [x] **Milestone 4** — React Flow builder (canvas, custom nodes, config panel, save/load, validation)
- [x] **Milestone 5** — Redis queue and run creation (workflow_runs, POST run, enqueue, runs API)
- [x] **Milestone 6** — Worker and basic engine (consume jobs, validate, topological execution, status updates)
- [x] **Milestone 7** — Trace event pipeline (emit → Redis + ClickHouse, trace retrieval API)
- [x] **Milestone 8** — WebSocket live tracing (WS endpoint, builder Run button, live panel, node status)
- [x] **Milestone 9** — Agent & tool nodes (model provider abstraction, calculator/mock_search, model/tool trace events)
- [x] **Milestone 10** — Retry & fallback (RetryManager, timeouts, fallback model, retry_scheduled/fallback_used events)
- [x] **Milestone 11** — Run detail page (`/runs`, `/runs/:runId`: metadata, metrics, I/O, trace timeline, event detail)
- [x] **Milestone 12** — Replay (replay endpoint, `replay_of_run_id` linkage, Run Detail replay button + replays list)
- [x] **Milestone 13** — Diff (diff endpoint + service, `/runs/:a/diff/:b` page, original↔replay compare links)
- [x] **Milestone 14** — Eval harness (`eval_results`, 6 evaluators, eval endpoints, Run Detail eval section)
- [x] **Milestone 15** — UCB model router (`model_routing_stats`, UCB selection, `routing_decision` traces, `/routing` dashboard)
- [x] **Milestone 16** — Template gallery (`templates` table, startup seed, gallery page, clone-to-workflow)
- [x] **Milestone 17** — Usage tracking + mock/Stripe-test billing (`usage_events`, `/usage` dashboard)
- [x] **Milestone 18** — Deployment readiness (Dockerfiles, `render.yaml`, `vercel.json`, prod env/CORS/WS config, deploy docs)
- [x] **Milestone 18.5** — Free hosted demo mode (deployment-mode flags, Postgres trace fallback + TraceStore abstraction, in-API mock executor, ClickHouse-optional health)
- [x] **Runtime upgrade (13 phases)**:
  - budgets;
  - durable execution;
  - idempotent tools;
  - parallel DAG + back-pressure;
  - benchmarks;
  - local-model evaluation + routing;
  - security;
  - conditional routing;
  - observability;
  - performance;
  - CI;
  - reference workflows;
  - docs.

  See [`docs/upgrade/PROGRESS.md`](./docs/upgrade/PROGRESS.md).
- [x] **Enhancement program II (13 phases)**:
  - independent audit;
  - distributed invariants;
  - dynamic agents;
  - in-flight cancellation;
  - online routing;
  - evaluation validity;
  - sessions;
  - durability profiling;
  - reliable live traces;
  - browser E2E;
  - sustained load;
  - connectors, plugins and webhooks;
  - release-candidate review.

  See [`docs/upgrade/PROGRESS-II.md`](./docs/upgrade/PROGRESS-II.md) and the
  [release package](./docs/release/README.md).
- [x] **Enhancement program III (Phases 27–37)**:
  - security remediation (CSP, connector egress, plugin sealing, session
    bounds, a burst deadlock fix);
  - runtime correctness (trace timestamps, legacy queue bridge, guarded
    downgrades, queue lanes);
  - redesigned product: design system, landing page, dashboard, builder,
    run debugger, routing and evaluation UI, demonstrations;
  - frontend performance and accessibility checks;
  - release preparation.

  See [`docs/upgrade/PROGRESS-III.md`](./docs/upgrade/PROGRESS-III.md) and the
  [release package](./docs/release/README.md). Contributing:
  [`CONTRIBUTING.md`](./CONTRIBUTING.md).
