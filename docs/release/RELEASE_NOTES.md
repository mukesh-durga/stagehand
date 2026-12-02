# Release notes: runtime hardening + enhancement program II

Branch `enhancement-ii`, 27 commits on top of `main` @ 591f9d1:

- Program I (14 commits): runtime hardening, Phases 1–13;
- Program II (13 commits): Phases 14–26. Phase 26 is this release-candidate
  review.

**Status: release candidate.** It is verified locally, as listed under
"Verification". It has **not** been deployed, run on GitHub Actions, or
independently audited.

## What changed, by area

### Execution engine (Program I; Program II Phases 15, 17, 21)

- **Durable execution:**
  - runs are leased with fencing tokens;
  - steps are checkpointed;
  - a dead worker's run is resumed by another worker from its last
    checkpoint;
  - the transactional outbox plus a sweeper make dispatch recoverable;
  - poison messages are dead-lettered.
- **Side effects run through a receipt guard,** with a stable idempotency key
  per invocation:
  - transactional tools are exactly-once within Postgres;
  - keyed tools are deduplicated by the target;
  - other tools pause for human reconciliation when their outcome is unknown.
- **Parallel DAG execution** with a concurrency limit. Per-run budgets: cost,
  tokens, steps, runtime, retries.
- **Cancellation reaches in-flight model calls** (Phase 17).
- **Durability overhead was profiled and reduced** (Phase 21) without
  weakening any guarantee.

### Agents, routing and evaluation (Phases 16, 18, 19)

- **Dynamic tool-calling agents** with a save-time tool allowlist. The model
  cannot change it.
- **Online adaptive model routing:** UCB1, discounted and sliding-window
  variants, with routing decisions recorded and rewarded.
- **Evaluation:**
  - leakage-guarded splits;
  - an agent-quality suite;
  - a validity check for the LLM judge.

### Security (Phase 20)

- **Sessions:** short access tokens bound to revocable server sessions;
  rotating refresh cookies, with reuse detection.
- **Admin-only platform data;** the role is granted only by the operator
  CLI.
- **Tenant isolation** on every route, checked by a route-inventory test.

### Live tracing and UI (Phases 22, 23)

- **Live stream delivery:**
  - each event carries a stream offset;
  - resume, reset detection and pause handling;
  - client de-duplication;
  - backfill from the trace store.
- **The run page streams live,** and explains why a run ended as it did.
- **Browser end-to-end suite:** 13 Playwright tests (+1 optional real-model
  test) on an isolated stack. Writing it found 5 product defects, now fixed.

### Scalability (Phase 24)

- **Sustained-load harness** (`benchmarks/soak.py`). Saturation points and
  bottlenecks were measured on one laptop; see Verification.
- **Fixed: the global admission lock is held for less time** (+10–16% run
  creation ceiling).
- **Fixed: live event lists now expire after 15 min instead of 24 h.**
  Redis no longer grows by ~14 KB per run for a day.

### Integrations (Phase 25)

- **Versioned connector contract** (`stagehand.connector/v1`):
  - operator-configured connections;
  - typed integration errors;
  - deadline-guarded lookups (fixes audit finding A-TL-7);
  - per-connection account scope (`allowed_owners`).
- **Example connectors:** helpdesk, docstore and knowledge, against local
  **mock** systems.
- **Provider plugins** via `STAGEHAND_PLUGINS`. An OpenAI-compatible provider
  was tested against local Ollama.
- **Inbound HMAC-signed webhooks,** with exactly one run per event id.

### Release candidate fixes (Phase 26)

- **A fresh install from `.env.example` did not start.** Blank values in the
  template failed boolean parsing. Blank now means "use the default".
- **Unpinned `ruff`.** A fresh dev install pulled a newer version that fails
  lint on unchanged code, which would break GitHub CI on its first run.
  `ruff` is now pinned exactly.
- **The clean-install check script hid failures** (exit 0). It now propagates
  the status.
- **A heartbeat that ticked just after a run finished dropped its
  `run_completed` trace event,** and logged a false "lease lost" (A-RC-1).
  Found by the clean-install check; fixed, with a deterministic regression
  test.
- **`stagehand-clickhouse` kept restarting** in the shared local VM. Its own
  `metric_log` / `trace_log` / `text_log` merges ran out of memory. They are
  now disabled through `infra/clickhouse/config.d/system-logs.xml`
  (A-SC-4, mitigated).

## Breaking changes and required actions

See [MIGRATION.md](MIGRATION.md):

- 9 additive migrations: 0011 → 0019.
- Everyone signs in again after the upgrade.
- Workflows from before ownership must be claimed.
- The worker and API must be upgraded together.

## Verification (Phase 26, 2026-12-02, Apple M3 Pro, local)

| Check | Result |
|---|---|
| API tests | 317 passed |
| Worker tests | 401 passed, 1 skipped (opt-in real-Ollama test; passed when enabled) |
| Web unit tests / type-check / build | 51 passed / clean / builds |
| Browser E2E | full suite 13/13; smoke 6/6 |
| Lint | ruff clean (api, worker, evals, demos, benchmarks) |
| Local CI (`scripts/ci_local.sh`) | all stages pass |
| Container images | API and worker images build; the API image contains migration 0019 and the webhook route; the worker image registers the example connectors |
| Clean install (`scripts/clean_install_check.sh`) | fresh copy, new venvs, `npm ci`, all suites, services start, health OK, graceful SIGTERM (run completes on attempt 1, exit 0), SIGKILL recovery (run completes on attempt 2) |
| Upgrade from `main` (0010) | old account signs in; claimed workflow visible; run queued on the legacy list is re-published and completes; replay, new runs, webhooks work ([evidence](evidence/upgrade_from_main.json)) |
| Upgrade from Program I (0016) | the old worker's completed run and its 10 trace events are readable; replay, new runs and webhooks work ([evidence](evidence/upgrade_from_program_i.json)) |
| Migrations | round-trip on a scratch DB (test suite); single head 0019 |
| Secrets in history | none: scan of `main..HEAD` finds only deliberate fake test vectors; no env/key files tracked |
| Benchmark reproducibility | `soak.py --experiment smoke` re-run on this tree: 53/53 runs terminal, 2 worker kills → 3 recoveries, 6 duplicate deliveries → 6 tickets for 6 side-effect runs; `infra_bench smoke` passes in local CI |

**Measured characteristics.** Each comes from a dated result file. All are
from one laptop, and **none is a production capacity figure**.

| | Value | Source |
|---|---|---|
| Crash recovery (Program I) | 120/120 runs completed, 0 duplicate tickets, with a worker SIGKILLed mid-run | `docs/experiments.md` |
| Durability overhead vs the non-durable worker | Program I: 9.5% (1 worker) / 14% (4); after Phase 21: 8.9% / 6.4% (median of 9) | `docs/performance.md` |
| Run creation, 1 API process | knee ≈ 155 runs/s (mock inference) | `benchmarks/results/phase24/` |
| Mixed workload, 16 run slots | knee ≈ 30 runs/s (slot-bound) | same |
| 10 min sustained at 17 runs/s | 10,422 runs, 100% completed, p99 queue wait 45 ms, flat worker memory | same |
| Faults under load (9 kills, 525 duplicate deliveries) | 5,125/5,125 runs terminal, exactly one ticket per side-effect run | same |
| Adaptive routing, offline replay (2 local Qwen models, 82 held-out tasks) | frozen-greedy UCB1: 96.3% of the 3B model's quality at −20.5% latency; the production policy (keeps exploring, c = 0.5): 95.0% at −26% | `docs/routing.md` |
| Adaptive routing, online (80 real steps, 3 seeds) | best learner (sliding window) reward 0.826 vs 0.844 for always-strong and for the rule table: **learning did not beat a good fixed choice at this horizon**; routing overhead ≈ 7 ms/step | `docs/routing.md` |

## Known limitations

- **Not deployed, and CI has not run on GitHub** (pushing needs
  authorization).
- **No Content-Security-Policy header yet.** See
  [security.md](../security.md#remaining-risks-before-a-public-deployment).
- **Connectors only talk to local mock systems.** No commercial product
  integration exists or is claimed.
- **The global admission lock still caps run creation** at roughly 200
  runs/s on this machine (A-SC-2).
- **FIFO queue without class priority:** short runs wait behind long ones
  past the knee (A-SC-3).
- **ClickHouse restarts (A-SC-4) are mitigated but not yet shown to be
  gone** over a long period.
- **Benchmark limitations:**
  [benchmark-limitations.md](benchmark-limitations.md).
