# Enhancement Program III: tracker

Release hardening, product experience and demonstration readiness
(Phases 27–37).

- **Branch:** `enhancement-iii`, created from `enhancement-ii` @ `4418190`.
  All 27 earlier commits are preserved.
- **Commits:** one scoped commit per phase. No push, merge or public deploy.
- **Constraints:**
  - no paid services;
  - Ollama and all existing providers are kept;
  - no shared infrastructure is restarted;
  - Veylattice, Onboard.dev and other projects' containers are not touched;
  - database contents are preserved.

**Resume point:** the first row below that is not `done`.

| Phase | Title | Status | Commit |
|---|---|---|---|
| 27 | Final security remediation | done | `4e7cbc2` |
| 28 | Runtime correctness and migration fixes | done | (this commit) |
| 29 | Design system and visual identity | pending | |
| 30 | Animated landing page | pending | |
| 31 | Dashboard command center | pending | |
| 32 | Workflow builder | pending | |
| 33 | Run debugger and observability | pending | |
| 34 | Model intelligence and evaluation UI | pending | |
| 35 | Interactive demonstrations | pending | |
| 36 | Frontend performance and quality | pending | |
| 37 | Release preparation | pending | |

## Phase 27: final security remediation

**Done.** Each item below has a test that fails without the change.

- **Content-Security-Policy and security headers.**
  - **API:** a deny-all CSP and the standard headers on every response,
    including 404, 422 and 500. HSTS behind HTTPS.
  - **Web:** a strict CSP built from `VITE_API_BASE_URL`, with no inline
    script, no eval and no third-party origins:
    - a `<meta>` tag in the build;
    - HTTP headers from `vite preview`;
    - static headers in `vercel.json`.
  - **E2E against the production build:** the browser suite now runs the
    built app. `security.spec.ts` checks the headers and fails on any
    violation across the canvas, a live WebSocket run and the analysis
    pages. A negative control showed the watcher detects violations.
- **Connector egress.** `netpolicy.py`:
  - resolves once per request, validates every address and connects to the
    validated one (closes DNS rebinding);
  - always refuses cloud metadata, link-local, multicast and reserved
    addresses;
  - allows loopback only for loopback names, and private ranges only inside
    `INTEGRATION_ALLOWED_PRIVATE_CIDRS`;
  - refuses redirects;
  - is tested with a rebinding resolver against a real local server, which
    receives nothing.
- **Plugins.** Registration is bounded:
  - module names only;
  - sealed after `register(api)`;
  - no replacing built-in or registered tools, providers or connectors;
  - load logged with the file path;
  - errors name the plugin.

  The docs state that plugins are trusted in-process code and **not
  sandboxed**.
- **Session lifetime.**
  - Production refuses `JWT_EXPIRES_MINUTES` above 60 and `SESSION_DAYS`
    outside 1–90. Development warns above 60.
  - The local `.env` override of 1440 (from before refresh sessions) was
    changed to 15. It has a comment and a backup in the session scratchpad.
    No other `.env` line was changed.
- **Authorization flake investigation.**
  - `test_other_users_resources_are_not_found` was not reproduced:
    - 25 sequential runs;
    - 48 runs across 6 concurrent processes;
    - 9 full-suite runs, 3 at a time.
  - One different failure appeared in the concurrent full suites:
    `test_capacity_frees_when_runs_finish` got a 429. The cause is test
    isolation only: `test_admission_is_atomic_under_concurrency` commits
    real rows, which a *concurrent* suite on the same database counts toward
    the global capacity of 2. CI runs one suite per database, so this is not
    a product defect. It is documented here; the test is unchanged.
  - **New:** a real-concurrency authorization test in the browser suite.
    The intruder sends 480 parallel foreign requests across 12 routes while
    the owner edits the workflow and starts runs. All 480 must be 404, and
    no owner data may change.
- **New defect found and fixed (A-P27-1): burst deadlock.**
  - The concurrency test made the API stop answering. Threads were blocked
    on the DB pool, while the requests holding connections needed threads to
    release them; the result was 500s after 30 s.
  - **Fix:** `ConcurrencyLimitMiddleware`, which admits at most as many
    requests as the pool has connections. Others wait in the event loop, then
    get 503 + Retry-After.
  - **Tests:**
    - a small-scale regression test with the real pool fails before the fix;
    - the E2E test now finishes 480 requests in about 2.6 s.

**Tests:**
- API: 317 → 327;
- worker: 401 → 444, with 1 skipped (new `test_egress_policy.py`);
- E2E: 13 → 16.

**Not claimed:**
- an independent penetration test;
- a CSP validated on a real deployment;
- sandboxing of plugins.

## Phase 28: runtime correctness and migration fixes

**Done.**

- **Legacy queue delay (A-RC-4).** Runs queued on `main`'s Redis list after
  an upgrade used to wait for the 300 s re-dispatch. The outbox sweeper now
  bridges that list onto the stream on its next pass.
- **Future-dated traces (A-P28-1).** `clickhouse_connect` read naive
  datetimes as local time, so every event on this EST host was stored
  +5 h in the future.
  - Fixed on write in the worker and the API, and on read.
  - The test sets `TZ=America/New_York` against a scratch ClickHouse
    database.
- **Worker failure under load.** Not reproduced: 4 worker suites with 6 CPU
  burners passed.
- **Health status initialization (A-FE-5).** The app shell now polls health
  through a shared store with one in-flight request. Before, the header read
  "Unknown" until the Dashboard was visited. The web part of this fix ships
  in the Phase 29 commit because it shares `AppShell.tsx` with the redesign.
- **ClickHouse memory (A-P28-5).** `infra/clickhouse/config.d/low-memory.xml`:
  - a 1 GiB server cap and smaller caches;
  - vertical merges;
  - log rotation.

  RSS fell from 505 to 252 MiB.
  - **Incident (A-P28-4).** A first version of the file caused 10 restarts
    of `stagehand-clickhouse` over about 2 minutes. It was fixed and
    start-tested in a throwaway container. No data was lost, and no other
    container was affected.
- **Migration safety (A-P28-2).**
  - Every data-dropping downgrade refuses to run while its data exists,
    unless `STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE=1`.
  - What each downgrade deletes is listed in `docs/release/MIGRATION.md`.
- **Queue priority and fairness (A-SC-3).**
  - The first design, weighted round-robin 3:1, was **measured as harmful**
    in two A/B pairs: throughput −23% to −31%, short-run p99 up 63–66%.
  - It was replaced by short-first with aging and a long-slot cap.
  - Two new A/B pairs:
    - throughput +17–21%;
    - short-run p99 queue wait 25–26 s → 3–4 s;
    - long runs' p99 +7–34%, the stated cost.

  No run got stuck, and every run completed.
- **Request gate A/B.** No detectable throughput effect: the difference is
  within ±15% noise.
- **Admission lock.** Profiled in Phase 24 and not redesigned. Its ceiling,
  about 205 runs/s, is about 7× above the execution knee of about 30 runs/s,
  so no relevant workload is admission-bound.
  - Write-up: `docs/scalability.md`, "Phase 28".

**Tests:**
- API: 327 → 330 or more;
- worker: 444 → 455 or more, including the new `test_lanes.py` and
  `test_trace_timestamps.py`, plus new sweeper tests.

The exact final counts are in the Phase 37 report.
