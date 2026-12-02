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
| 28 | Runtime correctness and migration fixes | done | `b3ed510` |
| 29 | Design system and visual identity | done | `b5689a6` |
| 30 | Animated landing page | done | `5d9f3f1` |
| 31 | Dashboard command center | done | `c1b8c20` |
| 32 | Workflow builder | done | `79a5b5e` |
| 33 | Run debugger and observability | done | `317d5ce` |
| 34 | Model intelligence and evaluation UI | done | `0322610` |
| 35 | Interactive demonstrations | done | `c8186d6` |
| 36 | Frontend performance and quality | done | `24adb3c` |
| 37 | Release preparation | done | (this commit) |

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

## Phase 29: design system and visual identity

**Done.**
- **Tokens.** Tailwind tokens are defined as HSL triplets, so every color
  takes an alpha:
  - surfaces, borders, text inks;
  - accent (violet), with cyan, indigo, warning and info;
  - radii, elevation shadows e1–e3, glow and focus;
  - easing and durations;
  - a type scale from `2xs` to `6xl`.
- **Fonts.** Inter and JetBrains Mono are self-hosted from
  `@fontsource-variable` 5.3.0, with exact versions and no third-party
  origin, which the CSP requires.
- **Contrast.** WCAG contrast was computed, not estimated. `subtle` and
  white-on-primary were retuned to pass AA. Violet on the overlay surface is
  4.0:1, so violet text uses `accent-foreground`. The table is in
  `docs/design-system.md`.
- **Components.**
  - Rewritten: button (variants and `loading`), card, badge, input, select,
    textarea, label/Field, status badge.
  - New: status pills for every execution state, dialog (focus trap,
    Escape, focus return), menu, tooltip, WAI-ARIA tabs, table, kbd, empty,
    error and loading states, stat.
  - Charts: line, bar list, stacked bar, column chart and sparkline, in
    plain SVG with no chart library. The categorical palette passed the
    dataviz validator on the dark surface. Every chart also renders a hidden
    data table.
- **App shell.**
  - grouped navigation (Build / Observe / Operate), with a mobile drawer;
  - breadcrumbs;
  - API and DB health pills (the A-FE-5 web fix);
  - a ⌘K command palette;
  - a skip link.
- **Reference page.** `/design-system`, documented in
  `docs/design-system.md`.

## Phase 30: animated landing page

**Done.**
- **Hero.** "The runtime for reliable AI agents." with an 8-stage animated
  run (packets on edges, node states, a worker crash and recovery, and a
  trace panel).
  - Play, pause and step controls.
  - Pauses off-screen (IntersectionObserver).
  - Honors reduced motion.
  - Labelled on the page as an illustration, not a measurement.
- **Measured figures only:**
  - 120/120 and 5,125/5,125 runs completed;
  - 3.3× throughput from 4-way branch parallelism;
  - an in-flight model call returns 24 ms after cancel (median of 6).
- **Routing section.** It states that online adaptive routing scored below
  always-strong: 0.826 against 0.844.
- **Sign-in and sign-up.** Both now use a shared `AuthShell`.
- **Not added:** logos, testimonials, customer counts or partnerships.

## Phase 31: dashboard command center

**Done.** Every panel shows live data, refreshed by polling:
- KPIs with sparklines and an executions chart;
- active executions and recent runs;
- runtime health;
- queue and workers (admin only);
- models by latency;
- routing performance;
- outcomes, with budget, reconciliation and dead-letter counts;
- recent activity.

New accounts get onboarding steps instead of empty charts.

## Phase 32: workflow builder

**Done.**
- **Nodes.** Every execution state has its own look: running, retrying,
  recovered, checkpoint reused, failed, skipped, cancelled, needs
  reconciliation, waiting and not run.
  - Nodes show retry counts, the tool currently running (spinning) or the
    tool-call count, and latency.
  - Router nodes show one labelled handle per branch.
  - Edges show the branch taken, branches not taken (dashed), and flow into
    running nodes (animated).
- **Palette.** Descriptions, drag and drop onto the canvas, and the number
  keys 1–5.
- **Keyboard shortcuts.** ⌘S, ⌘↵, ⌘D, ⌫, F, Esc and ?. A shortcut sheet
  lists them.
- **Validation and saving.**
  - Live validation shows an issue count, and the list opens on demand.
  - A Modified/Saved indicator; a new workflow's first save now keeps
    "Saved" (the A-FE-5 part).
- **Versions.** A version picker loads an earlier version onto the canvas;
  saving it creates a new version.
- **Runs.** Run and Stop controls, with cooperative cancel.

## Phase 33: run debugger

**Done.**
- **Layout.** The run page is a sectioned debugger: Story, Graph, Timeline,
  Models & tools, Budget, Recovery, Input & output and Evals. A sticky
  section nav tracks scroll position (scroll-spy).
- **Key numbers.** Duration, tokens, cost, model calls, tool calls, retries
  and attempts.
- **Execution graph.** A read-only canvas of the run's own workflow version,
  coloured by node state. Branches taken and skipped are drawn. Clicking a
  node opens its detail.
- **Story.**
  - Why a model was chosen (the router's reason);
  - why a branch was skipped;
  - **why a tool was invoked** (new: the agent's request, checked against
    the allowlist and schema, and whether it was answered from a receipt);
  - how a failed worker was replaced;
  - which checkpoints were reused.
- **Models & tools.** A model call history with the router's reason, and
  tool invocations with outcomes (completed, failed, receipt reused,
  rejected, reconcile).
- **Recovery and durability timeline.** Lease lost, takeover, reused
  checkpoints, a resumed agent loop, and side effects needing
  reconciliation.
- **Error diagnostics.** A link to the failing step.
- **Live events** slide in as they arrive over the WebSocket. This is CSS
  only and disabled under reduced motion.
- **Large traces.** Still paged (200 rows) with throttled derivation. The
  new tables cap at 150 rows.
- **Run comparison.** Measures are marked better or worse
  (lower latency, cost and retries are better).

## Phase 34: model intelligence and evaluation

**Done.**
- **New API:** `GET /models`.
  - Configured roles, and the local Ollama server's reachability and
    installed models (probed with a 1 s timeout, cached for 15 s).
  - Whether remote keys are set, as booleans only; the keys themselves are
    never returned. Remote providers are never probed, since a probe would
    be paid.
  - 3 tests, including that a key never appears in the response.
- **Routing page.**
  - **Findings, stated as measured:** online, no learning policy beat
    always-strong on reward (0.844 vs best learner 0.826; default UCB1
    0.795). What the learners bought was latency. Offline, the default
    reached 95% of strong quality at 26% lower latency, and its reward was
    still lower.
  - **Providers and roles.**
  - **Policy comparison** (online and offline tabs): always lightweight,
    always strong, rule-based, UCB1 at c=0.5 and c=1, sliding window and
    discounted UCB. Shown: reward with seed ranges, quality, latency,
    strong share on easy and hard tasks (exploitation), regret, and
    adaptation steps. The numbers are **generated from the result JSON**
    (`scripts/gen-routing-evidence.py`), not typed by hand.
  - **UCB explainer.** An in-browser simulation, labelled as one, using the
    production formula on the matched workload. Stepping through decisions
    shows each model's mean plus exploration bonus, and whether a pick was
    exploration or exploitation. It compares how UCB1 and a sliding window
    adapt after a workload shift.
  - **Live store.** Model selection distribution and current UCB scores per
    route key.

## Phase 35: interactive demonstrations

**Done.** `/demos` has 4 demonstrations. All of them work without a paid
provider (the mock provider answers when no model is configured).
- **A. Incident triage.** Live: clones the reference template once and runs
  it. Recorded results: 8/8 completed and 4/8 queue accuracy during cold
  start.
- **B. Crash recovery.** A **recording**, labelled with its date: killed
  after `search`, completed on attempt 2, 1 ticket, only the in-flight step
  re-ran.
  - The reproduction command uses the reference runner, which starts its own
    API and workers on a private stream and kills only a worker it started.
  - The UI never stops a shared worker.
- **C. Adaptive routing.** Live: queues 6 tasks and shows the model chosen
  for each. It says that until evaluations arrive, these choices are
  exploration.
- **D. Governance.** Live:
  - a budget stop;
  - start-then-cancel;
  - skipped branches.

  Reconciliation is explained, with its reproducing test.
- **Generated figures.** All recorded figures are generated from
  `demos/results/reference_runs.json` (`scripts/gen-demo-evidence.py`).

## Phase 36: frontend performance and quality

**Done.**
- **Code splitting.** Route-level `React.lazy` with a Suspense boundary
  inside the shell.
  - Entry JS: 697.8 → 283.9 kB (gzip 210.2 → 89.9 kB).
  - React Flow loads only with the builder or the debugger.
- **Measured in Chrome** (`e2e/perf.spec.ts`; production build, localhost,
  no throttling):
  - landing FCP and LCP 320 ms;
  - no long tasks on any route;
  - hero animation and 100-node canvas panning at p95 16.7 ms per frame,
    with no frame over 33 ms;
  - node select to inspector in 33 ms.

  See `docs/performance.md`.
- **Browser tests.** 13 → 26 passing, including `redesign.spec.ts`:
  - axe WCAG 2.1 A/AA checks on 7 pages;
  - 390 px layouts;
  - reduced motion;
  - drag and drop, shortcuts, versions;
  - debugger sections;
  - routing honesty;
  - the budget demo.
- **Defects the new tests found:**
  - **A-P33-1, fixed:** an empty trace on a just-finished run, caused by
    the batched writer race.
  - **A-P36-2, fixed:** 5 accessibility violation types.
  - **A-P36-3, fixed:** sideways scrolling on phones (`sr-only` tables).
  - **A-P32-1, fixed:** React Flow default node styles leaking through.
  - **A-P36-1, documented, open:** leaving a page during a token refresh
    can end the session.

## Phase 37: release preparation

**Done.** Everything ran on the final tree on 2026-12-02, Apple M3 Pro.

- **Verification:**
  - API: 333 tests;
  - worker: 456 tests, plus 1 opt-in;
  - web: 61 unit tests, type-check and build;
  - browser E2E: 26 tests, plus 3 opt-in;
  - local CI;
  - clean install;
  - container smoke test;
  - upgrade rehearsals from `main` and from Program I;
  - migration head check;
  - secret scan and `npm audit`.

  All pass. Results are in `docs/release/RELEASE_NOTES.md`.
- **Defects found and fixed while preparing the release** (audit
  A-P37-1…3):
  - the crash-recovery recording on `/demos` claimed Ollama models, but
    that workflow ran on the mock provider;
  - the reproduction command shown beside it failed, because Ollama model
    names were required even for workflow C;
  - the builder's minimap covered the graph once the live panel opened;
  - the router condition editor cut off its operator.
- **Demo reproduction re-run:** `run_reference_workflows.py --only C`
  completed on attempt 2 after the SIGKILL, with 1 ticket. The recorded
  file was restored afterwards, so the page keeps its dated recording.
- **Docs:**
  - new: `CONTRIBUTING.md` and `docs/demo-walkthrough.md`;
  - updated: release notes, PR description, quick start, migration (new
    `.env` variables), release index (with the push and CI commands),
    release readiness, architecture (lanes, frontend) and security
    (A-P36-1);
  - 23 screenshots in `docs/release/screenshots/`.
- **CI:** `enhancement-iii` was added to the push triggers in `ci.yml`.
  Nothing has been pushed.
- **Machine:**
  - Stagehand's containers were not restarted in this phase;
  - the release checks used their own containers (`stagehand-rc-*`,
    removed afterwards) and scratch databases;
  - the Onboard containers restarted on their own during the phase; this
    work did not touch them.

