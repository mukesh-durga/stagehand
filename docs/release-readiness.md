# Release Readiness

**Status:** release candidate, verified locally (Phase 37, 2026-12-02; first verified in Phase 26).

- **Suitable for:** a *private* or staging deployment.
- **Not yet done:** deployment, a GitHub Actions run, an independent
  audit, and a penetration test.

The release package is in [release/](release/README.md): notes, migration,
quick start, benchmark limitations, screenshots and the PR description.

## Verified locally (2026-12-02, Apple M3 Pro)

| Check | How | Result |
|---|---|---|
| Lint | `ruff` 0.15.18, now pinned (api, worker, evals, demos, benchmarks) | clean |
| API tests | 333: unit, integration, security route inventory, migration round-trip and downgrade guards, webhooks, connector and model catalog | pass |
| Worker tests | 456 + 1 opt-in: durable execution, distributed invariants, idempotency, scheduler, queue lanes, routing, agents, integrations and egress policy; real Postgres + Redis | pass (the opt-in real-Ollama test passed when enabled in Phase 26) |
| Web | 61 unit tests, type-check, production build (entry 283.9 kB, 89.9 kB gzip) | pass |
| Browser E2E | Playwright against an isolated stack: 26 tests, including axe WCAG 2.1 A/AA on 7 pages, a 390 px phone check and reduced motion. Opt-in performance and screenshot specs also run | pass |
| Local CI | `scripts/ci_local.sh` | all stages pass |
| Clean install | `scripts/clean_install_check.sh`: fresh copy, new venvs, `npm ci`, `.env` from `.env.example`, migrate an empty DB, all suites, start the services, health, SIGTERM drain, SIGKILL recovery | pass (Phase 37, first attempt; in Phase 26 the first two attempts found A-RC-2 and A-RC-3, now fixed) |
| Upgrade | `scripts/upgrade_check.py --from main` (0010 → 0019) and `--from runtime-hardening --old-worker` (0016 → 0019) | pass ([evidence](release/evidence/)) |
| Migrations | single head `0019_webhooks`; upgrade → downgrade base → upgrade round-trip (test) | pass |
| Containers | `scripts/container_smoke_check.sh`: images rebuilt. Run from `.env.example` on the compose network against isolated DBs: migrations, 4 health checks, a run with agent + tool, `docker stop` mid-run (exit 0 after 3.3 s, run completed on attempt 1), 15 trace events in ClickHouse read back through the API | pass |
| Benchmarks reproducible | `soak.py --experiment smoke` (53/53 terminal under kills, duplicates and cancels; exactly one ticket per side-effect run); `infra_bench smoke` (in local CI) | pass |
| Secrets | scan of `main..HEAD` (Phase 26) and `enhancement-ii..HEAD` (Phase 37): only deliberate fake vectors in redaction tests; no env or key files tracked | clean |
| Dependencies | `npm audit --omit=dev`: 0 (Phase 37). Python runtime dependencies are unchanged since the [2026-12-01 review](security.md#dependency-review-2026-12-01) | clean |
| CI on GitHub | `.github/workflows/ci.yml` (`enhancement-iii` added to its push triggers) | **not run** (pushing needs authorization; commands in [release/README.md](release/README.md#publishing-the-branch-needs-the-owners-authorization)) |

## Defects found by the release review (all fixed or documented)

| ID | What | Fix |
|---|---|---|
| A-RC-1 | A heartbeat tick right after `finish()` marked the lease lost, so the emitter dropped `run_completed` | Refused renewals check whether the run ended under this lease's token. Deterministic regression test |
| A-RC-2 | Blank values in `.env.example` stopped both services from starting | Blank means default; tests in both apps |
| A-RC-3 | Unpinned `ruff` made a fresh install fail lint on unchanged code | Pinned exactly |
| A-RC-4 | Runs queued on `main`'s legacy list wait 300 s after an upgrade | Documented in [MIGRATION.md](release/MIGRATION.md) |
| A-SC-4 | `stagehand-clickhouse` restarted in the shared local VM (system-log merges out of memory) | System logs disabled via `infra/clickhouse/config.d/`. Long-run stability not yet demonstrated |

Details: [audit](audit/IMPLEMENTATION_AUDIT.md).

## Deployment configuration review

- **Startup order (compose `app` profile):**
  - Postgres, Redis and ClickHouse must be healthy before the API starts;
  - the API applies migrations (`start.sh`), then reports healthy;
  - the worker starts after the API and never migrates.
- **Graceful shutdown:** `stop_grace_period` (30 s) is longer than
  `SHUTDOWN_GRACE_SECONDS` (20 s). Verified natively (SIGTERM) and in a
  container (`docker stop`).
- **Configuration validation:**
  - **API:** refuses a missing or weak JWT secret in production, and
    `SameSite=None` without secure cookies. Webhooks stay off until
    `WEBHOOK_SIGNING_KEY` is set.
  - **Worker:** refuses unsafe lease timing, an unknown provider, and a bad
    integrations file or egress host.
- **Prerequisites:**
  [deployment.md](deployment.md#prerequisites-added-by-the-runtime-hardening-and-program-ii-releases)
  (Redis `maxmemory` + `noeviction`, connection limits, grace periods).
- **Failure recovery:** [runbooks.md](runbooks.md).

## Open before a public deployment

- **CI and branch protection:** run CI on GitHub (push the branch) and add
  branch protection.
- **Managed services, with backups.** Postgres; Redis with AOF persistence
  (pending messages are otherwise re-dispatched from Postgres after a restart,
  so runs are delayed, not lost); ClickHouse, or the Postgres trace fallback.
- **Security headers:** the CSP and headers exist (Phase 27) but are
  validated only against the local production build. Check them on the real
  host, and `vercel.json` in particular.
- **Remaining risks in [security.md](security.md#remaining-risks-before-a-public-deployment):**
  - no MFA or password reset;
  - plugins are unsandboxed operator code;
  - connector allowlists are hostname-based;
  - no penetration test.
- **Open engineering findings:**
  - A-P36-1 is **fixed** (final debugging pass, 2026-12-02) on the client
    only, without weakening reuse detection;
  - development-tooling advisories (2026-12-02): `npm audit` reports 0 in
    production dependencies. After `npm audit fix` (semver-compatible only),
    8 remain in test and build tooling, never shipped to users:
    - `@playwright/test` 1.52 → 1.65 (browser download over unverified TLS);
    - `vitest` 2 → 3 (major; tinypool, mocker);
    - `vite` 5 → 8 (major; esbuild dev server).
    Upgrade them in their own change and re-run the browser suite;
  - the admission lock ceiling (A-SC-2), profiled in Phase 28: run slots
    bind about 7× earlier on every workload measured, so it was not
    redesigned.
- **Capacity:** every capacity figure is from one laptop
  ([benchmark limitations](release/benchmark-limitations.md)). Measure on
  the target environment before any capacity planning.
