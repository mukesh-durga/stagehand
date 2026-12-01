# Release Readiness

**Status:** ready for a *private* or staging deployment. **Not deployed.** See
"Before a public deployment" at the end.

## Verified locally (2026-12-01)

| Check | How | Result |
|---|---|---|
| Lint | ruff (api, worker, evals, benchmarks) | clean |
| API tests | 225 tests: unit + integration + security + migration round-trip | pass |
| Worker tests | 231 tests: unit + durable/idempotency/scheduler/router on real Redis/Postgres | pass |
| Frontend | 7 unit tests (graph conversion, validation, WebSocket reconnect) + type-check + build | pass |
| Flakiness | all three suites run 3× back-to-back | no failures; one earlier flake (minute-boundary in a rate-limit test) fixed by an injectable clock |
| Migrations | 16 revisions: `upgrade head` → `downgrade base` → `upgrade head` on a scratch DB; single head | pass |
| Containers | `docker compose --profile app up --build` → end-to-end run (agent + idempotent ticket tool) completes; checkpoints, receipt, 14 trace events in ClickHouse; worker drains on SIGTERM and exits 0 | pass |
| Dependency audit | pip-audit (both apps), npm audit (prod) | 0 known vulnerabilities after upgrades |
| CI workflow | `.github/workflows/ci.yml` | **written and YAML-validated; steps executed locally via `scripts/ci_local.sh`. Not yet run on GitHub Actions** (nothing was pushed) |

## Bugs found while preparing the release

All three are fixed and covered by checks:

1. **The worker image could not start.** `worker/config.py` indexed
   `parents[3]` at import time, which doesn't exist at `/app` in the container.
   The image had never booted; this is a pre-existing bug. The API had the same
   problem and it had been fixed earlier.
2. **The API image was missing the tool catalog.** The catalog was read from
   `infra/`, outside the API build context. This came from Phase 3 of the
   upgrade, and it would have made every workflow save fail inside the
   container. The catalog is now packaged in `apps/api/app/data/`, and CI checks
   it inside the built image.
3. **ClickHouse was always "unhealthy".** The healthcheck used `localhost`,
   which resolves to IPv6 `::1` inside the container while ClickHouse listens
   on IPv4 only; this is a pre-existing bug. Nothing depended on its health
   until the app services did.

## Deployment configuration review

- **Startup order (compose `app` profile):** Postgres, Redis and ClickHouse
  must be healthy before the API starts. The API applies migrations
  (`start.sh`) and then reports healthy (`/health`). The worker starts only
  after the API is healthy, and never runs migrations itself.
- **Graceful shutdown:** the worker's `stop_grace_period` (30 s) is longer
  than `SHUTDOWN_GRACE_SECONDS` (20 s), so in-flight runs either finish or hand
  off at a step boundary.
- **Resource limits:** 1 CPU / 512 MB per api/worker container (compose
  `deploy.resources`).
- **Configuration validation:**
  - API: production refuses a missing or short JWT secret.
  - Worker: refuses unsafe lease/heartbeat/visibility timing, an unknown
    `MODEL_PROVIDER`, and `openai` without a key.
  - Both validate types via Pydantic settings.
- **Environment reference:** `.env.example`, grouped by subsystem with links
  to the relevant docs.
- **Failure recovery:** [runbooks.md](runbooks.md).

## Before a public deployment (not done; needs decisions or paid resources)

- Run CI on GitHub (push the branch), and add branch protection.
- **Managed services:**
  - Postgres with backups;
  - Redis with AOF persistence. Without it, a Redis restart loses pending
    messages; the sweeper re-dispatches them from Postgres, so runs are
    delayed, not lost;
  - ClickHouse, or accept the Postgres trace fallback and its measured cost.
- Production secrets: `JWT_SECRET_KEY` (≥ 32 random characters),
  `METRICS_TOKEN`, provider keys.
- `TRUST_PROXY_HEADERS=true` only behind a proxy that sets `X-Forwarded-For`.
- Address the remaining risks listed in [security.md](security.md): token
  revocation, `localStorage` JWT, fail-open rate limiting, and no independent
  penetration test.
- Browser-level end-to-end tests (Playwright or similar). The UI is
  type-checked and unit-tested, but no browser automation runs today.
