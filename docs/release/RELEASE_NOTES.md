# Release notes: runtime hardening, enhancement programs II and III

Branch `enhancement-iii`, 50 commits on top of `main` @ 591f9d1:

- Program I (14 commits): runtime hardening, Phases 1–13;
- Program II (13 commits): Phases 14–26;
- Program III (11 commits): Phases 27–37;
- final debugging and real-inference validation (1 commit);
- design refinement (11 commits), described first below.

**Status: release candidate.** It is verified locally, as listed under each
program's "Verification". It has **not** been deployed, run on GitHub
Actions, penetration-tested independently, or used in production.

## Design refinement (2026-12-02)

A frontend redesign built from seven supplied reference images. The engine,
the API contracts, authentication and tenant isolation are unchanged; one
backend line changed to fix a defect the new dashboard exposed.

- **Visual identity.** Ink-blue surfaces, one light per page, and one colour
  per node kind that is kept apart from the colours for run state.
- **Landing page.** A larger runtime illustration (labelled as one), verified
  results with their conditions, feature panels with their own diagrams, and
  screenshots of the real product.
- **Dashboard.** A command center that draws the latest run as its graph.
- **Builder.** Typed nodes that show status, latency, the chosen model,
  fallback and retries; packets on an edge while its target runs; a
  right-click menu.
- **Run debugger.** A waterfall with a row per model and tool call, tagged
  events, and readable JSON.
- **Model intelligence.** A quality-against-latency chart of every policy.
  The page still states that no learning policy beat always-strong online.
- **Fixed:** HTTP 500 when two ClickHouse reads overlapped (A-P39-1);
  unfocusable scroll regions (A-P39-2); the debugger's section bar (A-P39-3);
  layout at 1280 px (A-P39-4).

Verification (local, Apple M3 Pro): 79 frontend unit tests, 33 browser tests
on the isolated stack, 3 browser tests on a real local model, and 350 API
tests pass; axe reports 0 violations on 30 page and viewport combinations;
the entry bundle is 289.6 kB (91.4 kB gzipped) against 286.6 kB before.
Details, before-and-after screenshots, recordings and limitations:
[docs/design-review/](../design-review/README.md).

The screenshots and recordings elsewhere in this release folder were taken
before the redesign.

## Final debugging pass (2026-12-02)

No new feature program: the whole system was run on real local inference,
walked through as a new developer, and inspected page by page. Defects are
A-P38-1…10 in [the audit](../audit/IMPLEMENTATION_AUDIT.md).

- **Real inference, end to end.**
  - `scripts/dev_stack.sh` starts the API (port 8010), two Ollama workers
    and the web app (5173) on Stagehand-specific ports.
  - `demos/validate_real_inference.py` passed 10 scenarios on
    `qwen2.5:0.5b`, `qwen2.5:3b` and `llama3.2:3b`; see
    [REAL_INFERENCE.md](REAL_INFERENCE.md).
  - Two real-model browser tests and the 23-step journey pass.
- **A-P36-1 fixed without weakening authentication.** Refreshes are sent
  with `keepalive`, coordinated across tabs with a Web Lock, and guarded
  against sign-out. Server-side reuse detection is unchanged.
  `e2e/auth-refresh.spec.ts` reproduces the race with a database row lock,
  and fails without the fix.
- **Builder.**
  - Renamed router branches can be wired (A-P38-1).
  - Agents can be pinned to an installed model (A-P38-2).
  - Token and time limits sit in the run bar.
  - Structured output, max tokens and temperature fields.
  - Mock-only controls appear only on the mock provider.
  - The builder works on phones (A-P38-3).
- **Honest numbers.** Local inference reads "free · local"; mock costs read
  "simulated" (A-P38-5).
- **Failures shown clearly.**
  - An unreachable API keeps the session and retries (A-P38-4).
  - Expected node failures name the node (A-P38-7).
  - A dropped live stream reconnects without losing or duplicating events
    (`e2e/resilience.spec.ts`).
- **Smaller fixes:**
  - fixed-width trace timestamps (A-P38-6);
  - a more patient model catalog probe (A-P38-8);
  - runs list with names and reasons;
  - a not-found page;
  - the live trace follows the newest event;
  - layout and accessibility fixes found by `scripts/inspect-ui.mjs`
    (A-P38-9, A-P38-10).
- **Verification (final tree, 2026-12-03):**

  | Check | Result |
  |---|---|
  | Local CI: lint, API, worker, web, both container images | pass. API: 349; worker: 458 (+1 opt-in skipped); web: 75 unit tests, typecheck, build |
  | Browser suite (mock provider, isolated stack) | 32 passed; 5 opt-in skipped (perf, screenshots, 3 real-model) |
  | Real-model browser tests (Ollama) | 3 passed: journey, real-model run, real-model tool call |
  | Real-inference scenarios (`validate_real_inference.py`) | 10/10 |
  | Reference workflows A, B, C | pass (see REAL_INFERENCE.md) |
  | Clean install (`WORKTREE=1`) | pass: graceful shutdown on attempt 1; recovery on attempt 2 |
  | Container smoke | pass: 15 trace events in ClickHouse |
  | Upgrade rehearsals from `main` and Program I | pass |
  | Migration heads | single head `0019_webhooks` (no schema change in this pass) |
  | Secret scan | no secrets (only the deliberate fakes in `test_redaction.py`) |
  | `npm audit` | 0 in production dependencies; 8 in test and build tooling (see release-readiness) |

  Visual inspection: every page at 1600, 1280 and 390 px by
  `scripts/inspect-ui.mjs`, with no overflow, clipped text or console
  errors after the fixes. Main bundle: 286.6 kB (90.8 kB gzipped), up from
  283.9 kB.
- **Open from this pass:** A-P38-11, an unclean ClickHouse restart during
  local CI. The cause is not proven and no data was lost.
- **Evidence:**
  - [screenshots-final/](screenshots-final/) and
    [recordings/](recordings/), captured from the running app by
    `apps/web/scripts/capture-evidence.mjs`;
  - [evidence/real_inference.json](evidence/real_inference.json).

## Program III (Phases 27–37)

Branch `enhancement-iii`, created from `enhancement-ii` @ `4418190`. It adds
11 phase commits; all 27 earlier commits are preserved.

### Security (Phase 27)

- **Content-Security-Policy and security headers on every API response.**
  The web app gets a strict CSP: no inline script, no eval, no third-party
  origins. It is delivered three ways:
  - a meta tag in the build;
  - preview server headers;
  - `vercel.json`.
- **Connector egress.**
  - DNS is resolved once and every address is validated; the connection goes
    to the validated address, which closes DNS rebinding.
  - Cloud metadata, link-local and reserved addresses are always refused.
  - Private ranges are allowed only if configured.
  - Redirects are refused.
- **Plugins.** The registration API is sealed after `register(api)`, and a
  plugin cannot shadow an existing tool, provider or connector. Plugins are
  documented as trusted, **unsandboxed** code.
- **Session bounds.** Production refuses access tokens longer than 60
  minutes and sessions outside 1–90 days.
- **Burst deadlock fixed.** Concurrent requests could exhaust the thread
  pool while the database pool waited on threads. A request gate sized to
  the DB pool now prevents it.

### Runtime correctness (Phase 28)

- **Trace timestamps** were stored 5 hours in the future on hosts behind UTC.
  They are now aware UTC end to end.
- **Legacy queue.** Runs left on the pre-durability Redis list run on the
  next sweep, not after 300 s.
- **Downgrades** refuse to delete data unless explicitly allowed; what each
  one deletes is documented.
- **Queue lanes** (short-first, aging, long-slot cap):
  - short-run p99 queue wait 25–26 s → 3–4 s;
  - throughput +17–21%;
  - long runs' p99 +7–34%.

  A weighted round-robin design was measured first, made things worse, and
  was replaced.
- **ClickHouse** got a low-memory server configuration (1 GiB cap). Its
  first version put `stagehand-clickhouse` into a restart loop for about
  2 minutes; that setting was removed (A-P28-4). Long-run stability is
  still not demonstrated.
- **Admission lock: profiled, not redesigned.** Run slots bind about 7×
  earlier than admission on every workload measured, so a redesign would
  only raise a run-creation benchmark number.

### Product experience (Phases 29–35)

- **Design system.** Tokens, self-hosted fonts and accessible components;
  SVG charts with hidden data tables. `/design-system`.
- **Landing page.** An animated run illustration, labelled as one, and
  measured results only. It states the online routing result where
  adaptive routing scored below always-strong.
- **Dashboard.** A live command center.
- **Builder.**
  - drag and drop, keyboard shortcuts and live validation;
  - versions and run/stop;
  - node states: retrying, recovered, checkpoint reused, reconciliation,
    skipped and tool activity;
  - animated edges.
- **Run debugger.**
  - Story: why a model, branch or tool was chosen, how a failed worker was
    replaced, which checkpoints were reused.
  - Execution graph, timeline, model and tool calls, budget, recovery
    timeline, I/O, evals.
  - Comparison of runs marks each change better or worse.
- **Model intelligence.**
  - `GET /models` (providers, local models, roles; no secrets).
  - Measured policy comparison, generated from the result files.
  - An in-browser UCB explainer, labelled as a simulation.
- **Demonstrations.** Four demos at `/demos`, usable without a paid
  provider. The crash demo is a dated recording, with a reproduction command
  that uses isolated workers.

### Frontend quality (Phase 36)

- **Code splitting.** The entry chunk fell from 697.8 kB to 283.9 kB (210.2 →
  89.9 kB gzip), and React Flow loads only with the builder or the
  debugger. See
  `docs/performance.md`, "Redesigned frontend in a real browser".
- **Accessibility.** axe checks (WCAG 2.1 A/AA) run on the landing,
  sign-in, dashboard, builder, run debugger, routing and demos pages.
  - Five violation types were fixed.
  - Mobile overflow was fixed.
  - A reduced-motion check was added.
- **Defects found by the new tests and fixed:**
  - a finished run's trace could load empty (the batched writer race);
  - React Flow default styles leaked onto the canvas.
- **Defect found and documented (open):** a session can end if the page is
  left during a token refresh (A-P36-1).

### Release preparation (Phase 37)

- **Fixed while reviewing the release screenshots:**
  - the crash-recovery recording on `/demos` was labelled with the Ollama
    models, but that workflow ran on the mock provider;
  - the builder's minimap covered the graph once the live run panel
    opened;
  - the router condition editor cut off its operator ("conta…").
- **Fixed while checking the demo commands:** the crash-recovery
  reproduction command shown on `/demos` failed, because the script
  required Ollama model names even for the mock-provider workflow.
- **New docs:**
  - `CONTRIBUTING.md`;
  - `docs/demo-walkthrough.md`;
  - quick start steps for the new pages;
  - new `.env` variables in `MIGRATION.md`;
  - 23 release screenshots in `screenshots/`.

### Verification (Phase 37, 2026-12-02, Apple M3 Pro, local)

| Check | Result |
|---|---|
| API tests | 333 passed (317 in Phase 26) |
| Worker tests | 456 passed, 1 skipped (the opt-in real-Ollama test) |
| Web unit tests / type-check / build | 61 passed / clean / builds; entry chunk 283.9 kB (89.9 kB gzip) |
| Browser E2E (full suite) | 26 passed. 3 opt-in specs skipped: performance, screenshots, real model. Ollama was not running, so the real-model spec was not run in this phase. Performance and screenshots ran separately and passed. |
| Accessibility | axe WCAG 2.1 A/AA on 7 pages: no serious or critical violations |
| Lint | ruff clean (api, worker, evals, demos, benchmarks) |
| Local CI (`scripts/ci_local.sh`) | all stages pass, including both container images |
| Clean install (`WORKTREE=1 scripts/clean_install_check.sh`) | fresh copy, new venvs, `npm ci`, all suites, services healthy; SIGTERM drain (exit 0, run completed on attempt 1); SIGKILL recovery (run completed on attempt 2) |
| Containers (`scripts/container_smoke_check.sh`) | 4 health checks OK; `docker stop` mid-run: exit 0 after 3.3 s, run completed; 15 trace events in ClickHouse, read back through the API |
| Upgrades (`upgrade_check.py --from main`, `--from runtime-hardening --old-worker`) | pass: old runs readable, replay and new runs complete |
| Migrations | single head `0019_webhooks`; round-trip in the API suite; data-dropping downgrades refuse without the override (P28 tests) |
| Demo reproduction | `run_reference_workflows.py --only C` re-run: SIGKILL mid-run, completed on attempt 2, 1 ticket, only the in-flight step re-ran |
| Secrets | `enhancement-ii..HEAD` scanned for key, token and private-key patterns: none; no env or key files tracked |
| Dependencies | `npm audit --omit=dev`: 0. New packages: two self-hosted font packages, plus axe for tests only. Python dependencies unchanged |
| CI on GitHub | **not run** (pushing needs authorization). `enhancement-iii` was added to the push triggers |


## Program II and earlier

### What changed, by area

#### Execution engine (Program I; Program II Phases 15, 17, 21)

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

#### Agents, routing and evaluation (Phases 16, 18, 19)

- **Dynamic tool-calling agents** with a save-time tool allowlist. The model
  cannot change it.
- **Online adaptive model routing:** UCB1, discounted and sliding-window
  variants, with routing decisions recorded and rewarded.
- **Evaluation:**
  - leakage-guarded splits;
  - an agent-quality suite;
  - a validity check for the LLM judge.

#### Security (Phase 20)

- **Sessions:** short access tokens bound to revocable server sessions;
  rotating refresh cookies, with reuse detection.
- **Admin-only platform data;** the role is granted only by the operator
  CLI.
- **Tenant isolation** on every route, checked by a route-inventory test.

#### Live tracing and UI (Phases 22, 23)

- **Live stream delivery:**
  - each event carries a stream offset;
  - resume, reset detection and pause handling;
  - client de-duplication;
  - backfill from the trace store.
- **The run page streams live,** and explains why a run ended as it did.
- **Browser end-to-end suite:** 13 Playwright tests (+1 optional real-model
  test) on an isolated stack. Writing it found 5 product defects, now fixed.

#### Scalability (Phase 24)

- **Sustained-load harness** (`benchmarks/soak.py`). Saturation points and
  bottlenecks were measured on one laptop; see Verification.
- **Fixed: the global admission lock is held for less time** (+10–16% run
  creation ceiling).
- **Fixed: live event lists now expire after 15 min instead of 24 h.**
  Redis no longer grows by ~14 KB per run for a day.

#### Integrations (Phase 25)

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

#### Release candidate fixes (Phase 26)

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

### Breaking changes and required actions

See [MIGRATION.md](MIGRATION.md):

- 9 additive migrations: 0011 → 0019.
- Everyone signs in again after the upgrade.
- Workflows from before ownership must be claimed.
- The worker and API must be upgraded together.

### Verification (Phase 26, 2026-12-02, Apple M3 Pro, local)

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

- **Not deployed.** CI now runs on GitHub, including native ARM64
  ([deployment-validation.md](deployment-validation.md)); real inference on
  the target VM is unmeasured. No independent penetration test.
- **Fixed in the final debugging pass: A-P36-1.** Leaving a page while a
  session restore is in flight no longer signs the user out. The fix is on
  the client: `keepalive` refreshes, a cross-tab Web Lock, and a sign-out
  generation. Server-side reuse detection is unchanged. See
  "Final debugging pass" below.
- **Connectors only talk to local mock systems.** No commercial product
  integration exists or is claimed.
- **The global admission lock caps run creation** at about 205 runs/s on
  this machine (A-SC-2). It was profiled in Phase 28 and not redesigned:
  run slots bind about 7× earlier on every workload measured.
- **ClickHouse memory (A-SC-4, A-P28-5)** is mitigated by the low-memory
  configuration, but not yet shown to hold over a long period.
- **Frontend timings are best case:** localhost, no network or CPU
  throttling. Phones on mobile networks were not measured.
- **Adaptive routing did not beat always-strong online** at the 80-step
  horizon measured. Its benefit there was latency, at lower quality.
- **Benchmark limitations:**
  [benchmark-limitations.md](benchmark-limitations.md).
