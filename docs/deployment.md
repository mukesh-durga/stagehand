# Deployment

Stagehand is **local-first**: everything runs on your machine with Docker Compose
(Postgres, Redis, ClickHouse) plus the API, worker, and frontend on the host. This
document covers taking that same code to a managed cloud deployment without
changing how local development works.

No secrets live in this repo. Every cloud secret is set in the provider dashboard.

- Self-hosting with Docker Compose (including Ollama and the multimodal tools): [deployment/self-hosting.md](deployment/self-hosting.md).
- The $0 free-tier plan and cost analysis (one VM; no deployment performed): [deployment/free-tier.md](deployment/free-tier.md).

---

## A. Architecture

```text
                    ┌─────────────────────────┐
                    │   Browser (user)         │
                    └────────────┬─────────────┘
                                 │ HTTPS + WSS
                                 ▼
        ┌────────────────────────────────────────────┐
        │  Vercel — Frontend (Vite/React static SPA)   │
        │  VITE_API_BASE_URL / VITE_WS_BASE_URL        │
        └───────────────┬──────────────────────────────┘
                        │ HTTPS (REST) + WSS (live traces)
                        ▼
        ┌────────────────────────────────────────────┐
        │  Render — stagehand-api (FastAPI / uvicorn)  │
        │  /health, /workflows, /runs, /ws/runs/...    │
        └───┬───────────────┬───────────────┬──────────┘
            │ enqueue runs   │ SQL           │ trace reads
            ▼                ▼               ▼
   ┌─────────────┐   ┌──────────────┐  ┌──────────────────┐
   │ Upstash     │   │ Neon/Supabase│  │ ClickHouse Cloud │
   │ Redis       │   │ PostgreSQL   │  │ (trace_events)   │
   └──────┬──────┘   └──────▲───────┘  └─────────▲────────┘
          │ consume runs    │ SQL                │ trace writes
          ▼                 │                    │
   ┌──────────────────────────────────────────────────────┐
   │  Render — stagehand-worker (engine + run consumer)     │
   └──────────────────────────────────────────────────────┘
```

- **Vercel** → frontend (static build)
- **Render** → API (web service) + worker (background service)
- **Neon / Supabase** → PostgreSQL (product/transactional data)
- **Upstash** → Redis (run queue + WebSocket trace fanout)
- **ClickHouse Cloud** → trace events / analytics

Render is the reference platform; **Railway and Fly.io work the same way** — see
[§G](#g-railway--flyio-notes). The same Dockerfiles and env vars apply everywhere.

---

## B. Required accounts

- **GitHub** — source repo
- **Vercel** — frontend hosting
- **Render** (or Railway / Fly.io) — API + worker hosting
- **Neon** (or Supabase) — managed PostgreSQL
- **Upstash** — managed Redis
- **ClickHouse Cloud** — managed ClickHouse (a hosted Docker instance also works)

---

## C. Step-by-step deployment

### 1. Push the repo to GitHub
```bash
git push origin main
```

### 2. Create the PostgreSQL database (Neon/Supabase)
- Create a project and copy the connection string.
- Stagehand accepts `postgres://`, `postgresql://`, or `postgresql+psycopg2://` —
  the scheme is normalized automatically. This becomes `DATABASE_URL`.

### 3. Create the Redis database (Upstash)
- Create a Redis database, enable TLS, and copy the `rediss://` URL → `REDIS_URL`.

### 4. Create the ClickHouse database (ClickHouse Cloud)
- Create a service, then note host, port (**8443**, TLS), user, and password.
- Set `CLICKHOUSE_SECURE=true` and `CLICKHOUSE_PORT=8443` for Cloud.
- The `trace_events` table is created automatically by the worker on first write
  (`ensure_trace_table`); no manual schema step is required. You may also apply
  `infra/clickhouse/schema.sql` ahead of time.

> **Deploying the free demo instead?** The `render.yaml` Blueprint at the repo root
> is the **free hosted demo** (API only, no worker, no ClickHouse). Skip this
> full-stack section and use [§H](#h-free-hosted-demo-mode-no-cost-linkedin-demo).

### 5. Deploy the API service
**Manual web service** (full production, with worker + ClickHouse):
- Environment: **Docker**
- Dockerfile path: `apps/api/Dockerfile`, Docker context: `apps/api`
- Health check path: `/health`
- Pre-deploy command: `alembic upgrade head`
- Start command: provided by the Dockerfile (`uvicorn app.main:app --port $PORT`)
- Add the API env vars from [§D](#d-required-environment-variables).

### 6. Run migrations
- Set the API service's **pre-deploy command** to `alembic upgrade head` so it runs
  automatically on every deploy.
- Manually (any host) you can run [`scripts/deploy_api.sh`](../scripts/deploy_api.sh),
  which installs deps, runs `alembic upgrade head`, then starts uvicorn.

### 7. Deploy the worker service
- Render: type **Background Worker**, Docker, Dockerfile `apps/worker/Dockerfile`,
  context `apps/worker`. No health check / port (it has no HTTP server).
- Start the worker **only after** migrations are applied (step 6). The worker never
  runs migrations itself. See [`scripts/start_worker.sh`](../scripts/start_worker.sh).

### 8. Deploy the frontend (Vercel)
- **New Project → Import** this repo.
- **Root Directory:** `apps/web`
- Framework: **Vite** · Build command: `npm run build` · Output: `dist`
- (`apps/web/vercel.json` already encodes this, including the SPA rewrite so deep
  links like `/runs/:runId` resolve to `index.html`.)
- Set the frontend env vars from [§D](#d-required-environment-variables).

### 9. Configure CORS and frontend env
- Set the API's `FRONTEND_URL` to the Vercel URL (e.g. `https://stagehand.vercel.app`).
  Add any extra origins to `BACKEND_CORS_ORIGINS` (comma-separated). `localhost:5173`
  and `localhost:5174` are always allowed.
- Set the frontend's `VITE_API_BASE_URL` to the API URL (e.g.
  `https://stagehand-api.onrender.com`). `VITE_WS_BASE_URL` is optional — when
  omitted, the WS URL is derived from the API URL (`https` → `wss`). Redeploy the
  frontend after changing `VITE_*` (they are baked in at build time).

### 10. Smoke test
Run the checklist in [§E](#e-smoke-test-checklist).

---

## D. Required environment variables

### API (`stagehand-api`)
| Variable | Required | Notes |
|---|---|---|
| `APP_ENV` | no | `production` |
| `FRONTEND_URL` | yes | Vercel URL; added to CORS allow-list |
| `BACKEND_CORS_ORIGINS` | no | Extra origins, comma-separated |
| `DATABASE_URL` | yes | Neon/Supabase connection string |
| `REDIS_URL` | yes | Upstash `rediss://` URL |
| `CLICKHOUSE_HOST` | yes | ClickHouse Cloud host |
| `CLICKHOUSE_PORT` | yes | `8443` for Cloud |
| `CLICKHOUSE_USER` | yes | |
| `CLICKHOUSE_PASSWORD` | yes | |
| `CLICKHOUSE_DATABASE` | yes | e.g. `stagehand` |
| `CLICKHOUSE_SECURE` | yes | `true` for Cloud |
| `OPENAI_API_KEY` | no | optional; mock provider used if absent |
| `ANTHROPIC_API_KEY` | no | optional |
| `CHEAP_MODEL_NAME` | no | |
| `STRONG_MODEL_NAME` | no | |
| `DEFAULT_EVAL_MODEL_NAME` | no | |
| `BILLING_MODE` | no | `mock` (default) or `stripe_test` |
| `STRIPE_SECRET_KEY` | no | test key only (`sk_test_...`) |
| `STRIPE_WEBHOOK_SECRET` | no | |
| `STRIPE_PRICE_ID` | no | |
| `JWT_SECRET_KEY` | **yes** | Random, ≥ 32 characters (`openssl rand -hex 32`); the API refuses to start in production without it |
| `COOKIE_SAMESITE` / `COOKIE_SECURE` | when web and API are different sites | `none` + secure (see section H) |
| `TRUST_PROXY_HEADERS`, `TRUSTED_PROXY_HOPS` | behind a proxy | Only when the proxy overwrites `X-Forwarded-For`; otherwise clients can choose their rate-limit identity |
| `METRICS_TOKEN` | no | Bearer token for Prometheus scraping of `/metrics`; admins can read it without one |
| `WEBHOOK_SIGNING_KEY` | to use webhooks | Webhooks answer 503 in production until it is set; rotating it invalidates every endpoint secret |
| `TOOL_CATALOG_EXTRA` | with connectors | Catalog exported from the worker's `INTEGRATIONS_FILE` (`export_catalog --integrations`) |

### Prerequisites added by the runtime-hardening and Program II releases

- **Run API and worker from the same release,** and migrate
  (`alembic upgrade head`) before starting either. See
  [release/MIGRATION.md](release/MIGRATION.md).
- **Redis:** set `maxmemory` with `noeviction`, and size it for the live
  event lists (about 14 KB per run for `LIVE_EVENTS_TTL_SECONDS`, default
  15 min). An evicting policy can silently drop queue entries.
- **Postgres connections:** each API process and each worker process can
  open up to its `DB_POOL_SIZE + DB_MAX_OVERFLOW`. The defaults are 10 + 20
  for the API and 10 + 10 for the worker. Check the provider's connection
  limit (Neon/Supabase free tiers are small).
- **Workers need a SIGTERM grace period** of at least `SHUTDOWN_GRACE_SECONDS`
  (default 20 s) from the platform, or runs are handed off by lease expiry
  instead of draining.
- **Connectors** (optional): `INTEGRATIONS_FILE`, `INTEGRATION_ALLOWED_HOSTS`
  and the referenced token env vars, on the worker only.
- **Not provided by Stagehand:** a Content-Security-Policy header, TLS
  termination, backups, and log shipping. Configure them in the hosting
  layer.

### Worker (`stagehand-worker`)
Same data-plane and AI variables as the API: `DATABASE_URL`, `REDIS_URL`, all
`CLICKHOUSE_*`, the AI model vars, plus `UCB_EXPLORATION_WEIGHT` (default `1.0`) and
`BILLING_MODE`. The worker has **no** CORS/`FRONTEND_URL`/Stripe vars.

### Frontend (Vercel)
| Variable | Required | Notes |
|---|---|---|
| `VITE_API_BASE_URL` | yes | API base URL, e.g. `https://stagehand-api.onrender.com` |
| `VITE_WS_BASE_URL` | no | Defaults to API URL with `wss://` |

---

## E. Smoke test checklist

- [ ] `GET /health` → `{"status":"ok"}`
- [ ] `GET /health/db` → `{"status":"ok","database":"connected"}`
- [ ] `GET /health/redis` → `{"status":"ok","redis":"connected"}`
- [ ] `GET /health/clickhouse` → `{"status":"ok","clickhouse":"connected"}`
- [ ] Frontend loads (no console CORS errors)
- [ ] Template gallery loads
- [ ] Clone a template into a workflow
- [ ] Run the workflow (run is created and enqueued)
- [ ] Live trace streams over WebSocket while the run executes
- [ ] Run detail page shows tokens / cost / latency / model / tool / retries
- [ ] Eval runs and stores a result
- [ ] Usage dashboard loads

---

## F. Troubleshooting

- **CORS error in browser console** — `FRONTEND_URL` (or `BACKEND_CORS_ORIGINS`) on
  the API does not match the exact Vercel origin (scheme + host, no trailing slash).
  Fix the value and redeploy the API.
- **WebSocket fails to connect** — the API base is `https` but the WS URL resolved to
  `ws://` (mixed content blocked). Ensure `VITE_API_BASE_URL` uses `https://` so it
  derives `wss://`, or set `VITE_WS_BASE_URL` explicitly. Confirm the host allows
  WebSocket upgrades.
- **Runs stay `queued` / Redis queue not consumed** — the worker isn't running or
  points at a different `REDIS_URL` than the API. Check worker logs and confirm both
  services share the same Redis URL.
- **ClickHouse connection issue** — for Cloud you must set `CLICKHOUSE_SECURE=true`
  and `CLICKHOUSE_PORT=8443`. A plaintext connection to a TLS port hangs or errors.
- **Migration failure** — run `alembic upgrade head` manually against `DATABASE_URL`
  and read the error. Ensure the DB user can create tables and the URL is reachable.
- **Frontend points at the wrong backend** — `VITE_*` vars are baked in at build
  time; changing them requires a redeploy of the frontend.
- **Worker stale / not running** — restart the worker service; verify it starts only
  after migrations have created the tables it queries.

---

## G. Railway / Fly.io notes

The Dockerfiles and env vars are platform-agnostic.

- **Railway** — create two services from this repo. For the API, set the Dockerfile to
  `apps/api/Dockerfile` (root `apps/api`) and a deploy/pre-start command of
  `alembic upgrade head`; Railway injects `PORT`. For the worker, use
  `apps/worker/Dockerfile`. Add the same env vars as in [§D](#d-required-environment-variables).
- **Fly.io** — `fly launch` per app using its Dockerfile. Bind the API to
  `0.0.0.0:$PORT` (the Dockerfile already does), set the health check to `/health`,
  and run `alembic upgrade head` as a release command. Run the worker as a separate
  app/process with no public service.

---

## H. Free Hosted Demo Mode (no-cost LinkedIn demo)

For a public demo on free tiers — no paid ClickHouse, no always-on worker — run the
API in **hosted demo mode**. The full ClickHouse + worker architecture still works
locally via Docker Compose; this mode only changes how the *deployed* app behaves.

What changes in `DEPLOYMENT_MODE=hosted_demo`:

| Concern | Local / full stack | Hosted demo |
|---|---|---|
| Frontend | Vite dev / Vercel | **Vercel free** |
| API | uvicorn / Render | **Render free web service** |
| Database | Docker Postgres | **Neon free Postgres** |
| Redis | Docker Redis | **Upstash free Redis** (live WS streaming) |
| ClickHouse | Docker / Cloud | **disabled** (`/health/clickhouse` → `disabled`) |
| Worker | separate process | **disabled** — API runs short mock runs in a background task |
| Traces | ClickHouse | **PostgreSQL** (`trace_events_pg` table) |
| AI | mock or real | **mock only** (deterministic, zero cost) |
| Billing | mock / stripe_test | **mock** |

How execution works without a worker: `POST /workflows/{id}/run` creates the run row
and schedules a **FastAPI background task** that runs a lightweight, mock-only
topological pass over the graph, emits the same trace events, stores them in
Postgres, and publishes them to Redis for the live WebSocket. Runs are short and
bounded by the same max-steps / max-runtime limits.

Graceful degradation:
- If Redis is briefly unavailable, the run still completes and the run-detail page
  shows the stored Postgres traces after completion (only live streaming is affected).
- ClickHouse being disabled never fails a deploy health check (`/health` is the
  health-check path; `/health/clickhouse` returns `disabled`).

> **First request may be slow.** Render free web services sleep after inactivity and
> cold-start on the next request (~30–60s). This is expected on the free tier.

### Deploy steps (free demo)

The `render.yaml` Blueprint at the repo root **is** the free-demo config — it deploys
only the API on the free plan with all the hosted-demo values baked in.

1. **Render → New → Blueprint → point at this repo.** It creates one service,
   `stagehand-api` (free plan, `/health` check, `alembic upgrade head` pre-deploy).
2. **Do not** deploy the worker — hosted demo runs execution inside the API.
3. **Do not** configure ClickHouse — it is disabled; traces go to Postgres.
4. Create a **Neon** Postgres DB → set `DATABASE_URL` (the only DB you need).
5. Create an **Upstash** Redis DB → set `REDIS_URL` (live WebSocket streaming).
6. Set `FRONTEND_URL` / `BACKEND_CORS_ORIGINS` to your **Vercel** URL.
7. Deploy the frontend on **Vercel** (root `apps/web`; see [§8](#8-deploy-the-frontend-vercel)).

The four `sync: false` values (`DATABASE_URL`, `REDIS_URL`, `FRONTEND_URL`,
`BACKEND_CORS_ORIGINS`) are the only ones you set in the dashboard — everything else
is committed in `render.yaml`.

### Render env vars for the free demo (API)

```env
APP_ENV=production
DEPLOYMENT_MODE=hosted_demo
CLICKHOUSE_ENABLED=false
WORKER_ENABLED=false
HOSTED_DEMO_EXECUTION=true
TRACE_STORAGE=postgres
BILLING_MODE=mock
AI_PROVIDER=mock
CHEAP_MODEL_NAME=mock-cheap
STRONG_MODEL_NAME=mock-strong
DEFAULT_EVAL_MODEL_NAME=mock-cheap
JWT_SECRET_KEY=<strong-random-secret>   # required in production (e.g. openssl rand -hex 32)
JWT_ALGORITHM=HS256
JWT_EXPIRES_MINUTES=15
SESSION_DAYS=14
# Vercel (web) and Render (API) are different sites: the refresh cookie must be
# SameSite=None; Secure. CSRF is then enforced by the X-CSRF-Token + Origin checks.
COOKIE_SAMESITE=none
COOKIE_SECURE=true
TRUST_PROXY_HEADERS=true
TRUSTED_PROXY_HOPS=1          # the number of proxies in front of the API
DATABASE_URL=<Neon URL>
REDIS_URL=<Upstash URL>
FRONTEND_URL=<Vercel URL>
BACKEND_CORS_ORIGINS=<Vercel URL>
```

> **Auth note:** sign-up and sign-in create real users in Postgres (bcrypt).
> Access tokens are short-lived and bound to a server-side session; the refresh
> token is an HttpOnly cookie (docs/security.md). Migrations run automatically
> through `alembic upgrade head` in `start.sh`. To grant the platform admin role
> (queue/worker health, metrics), run on the API host:
> `python -m app.cli set-role <email> admin`.
>
> Some browsers block third-party cookies even with `SameSite=None`. If the web
> app and API cannot share a site (a custom domain such as `app.example.com` +
> `api.example.com`), sessions will not survive a reload in those browsers;
> users sign in again.

Setting `DEPLOYMENT_MODE=hosted_demo` alone applies the `CLICKHOUSE_ENABLED`/
`WORKER_ENABLED`/`HOSTED_DEMO_EXECUTION`/`TRACE_STORAGE` defaults above — they are
listed explicitly for clarity. No worker service is needed; deploy only the API web
service (with `alembic upgrade head` as the pre-deploy command) and the frontend.

---

## Local development (unchanged)

```bash
make up                              # Postgres + Redis + ClickHouse via Docker
cd apps/api && source .venv/bin/activate && alembic upgrade head && \
  uvicorn app.main:app --reload --port 8000
cd apps/worker && source .venv/bin/activate && python -m worker.main
cd apps/web && npm run dev
```

Locally, leave `DATABASE_URL` blank to use the `POSTGRES_*` components and keep
`CLICKHOUSE_SECURE=false` with port `8123`.
