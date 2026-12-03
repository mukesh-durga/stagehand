# Browser end-to-end tests

Playwright tests drive the real web app, API, and worker processes in a
browser. They live in `apps/web/e2e/`; Phase 23 added them.

## Running

```bash
cd apps/web
npm run e2e                          # full suite
npm run e2e:smoke                    # the CI subset (@smoke)
npx playwright test e2e/routing.spec.ts
E2E_REAL_MODEL=qwen2.5:0.5b npm run e2e -- real-model   # optional, local Ollama
npx playwright show-report e2e/.report                   # after a run
```

**Prerequisites:**

- Stagehand's Postgres and Redis are running (`docker compose up -d postgres
  redis`).
- The API and worker venvs exist (`apps/api/.venv`, `apps/worker/.venv`).
- Locally, the tests drive the installed **Google Chrome**
  (`channel: "chrome"`), so no browser download is needed. To use
  Playwright's own Chromium instead, run `npx playwright install chromium`
  and set `E2E_BROWSER_CHANNEL=`.

### Added in the final debugging pass

| Spec | What it proves |
|---|---|
| `auth-refresh.spec.ts` | Session survives navigation or reload during a refresh (A-P36-1; the race is forced with a row lock on `auth_sessions` in `stagehand_e2e`); concurrent tabs; cross-tab sign-out; a reused rotated token still revokes the session |
| `resilience.spec.ts` | An unreachable API on reload keeps the session and recovers; a live WebSocket dropped mid-run (`page.routeWebSocket`) reconnects with every event exactly once |
| `journey.spec.ts` | The 23-step new-developer journey on a real local model (opt-in: `E2E_REAL_MODEL`) |
| `real-model.spec.ts` | Adds a dynamic tool call by an agent pinned to an installed model |

With `E2E_REAL_MODEL` set, the suite's API also reports Ollama in
`GET /models` and enables the local judge, so the builder lists the
installed models. Workers stay on the mock provider unless a spec starts an
Ollama worker.

### Test categories and explicit commands (Phase 64)

| Category | Command | Specs | Needs |
|---|---|---|---|
| Mock provider (default) | `npm run e2e` | every spec; opt-in specs skip themselves | nothing beyond the dev databases |
| CI subset | `npm run e2e:smoke` | tests tagged `@smoke` | same |
| Fault injection | `npm run e2e:fault` | resilience, recovery, reconciliation, budget-cancel, auth-refresh (10 tests) | same; kills and restarts its own workers |
| Real text model | `npm run e2e:real-text` | real-model, journey | Ollama with `qwen2.5:0.5b` (override with `E2E_REAL_MODEL`) and `qwen2.5:3b` |
| Real multimodal (vision, documents, speech) | `npm run e2e:real-multimodal` | real-multimodal (one test covers all three) | Ollama with `qwen2.5:3b`, `qwen2.5vl:3b`, `nomic-embed-text`; Tesseract; whisper.cpp |
| Performance | `npm run e2e:perf` | perf | a quiet machine |

Workers stay at 1 (`playwright.config.ts`). On the shared machine, run the
real-model, multimodal and performance commands under the `heavy` lock
(`/tmp/ai-dev-resource-locks/lockctl.py run heavy stagehand "<op>" -- <cmd>`).
Vision and audio are not separate specs: the real multimodal test runs them
in one browser session, so splitting them would double the model loads.

Since Phase 64 the whole suite can also run with `E2E_REAL_MODEL` set.
`analysis.spec.ts` used to assert the "set JUDGE_MODEL" message, which the
flag's local judge replaces. It now checks that message only when no judge
is configured, and never starts a real judge call itself; `journey.spec.ts`
covers the real judge. Verified: `analysis.spec.ts` passes with
`E2E_REAL_MODEL=qwen2.5:0.5b` and no model was loaded afterwards. Running
the whole suite with the flag runs the real-model specs too, which is real
inference: hold the shared `heavy` lock.

### Added with the design refinement (2026-12-02)

| Where | What it proves |
|---|---|
| `redesign.spec.ts`: "the right-click menu adds, duplicates and deletes nodes" | The canvas menu adds a node at the pointer, duplicates and deletes by keyboard, and closes on Escape without changing the graph |
| `redesign.spec.ts`: accessibility helper | Before axe measures a page, the helper scrolls through it and waits for entrance animations to finish, so contrast is measured on the settled page and the landing page is checked with every section visible. It polls with `page.evaluate`, because the app's Content Security Policy forbids the `eval` that `waitForFunction` needs |

Three scripts work on a running dev stack (not the isolated one) and change
nothing:

| Script | Output |
|---|---|
| `scripts/inspect-ui.mjs` | Screenshots of 16 pages at 1600, 1280 and 390 px, with findings for sideways overflow, clipped text, console errors and failed requests |
| `scripts/a11y-sweep.mjs` | An axe run on 15 pages at 1600 and 390 px |
| `scripts/record-evidence.mjs` | Video of the landing page and of a real run in the builder and debugger |

## Isolation

The global setup (`e2e/global-setup.ts` → `e2e/stack.ts`) builds a stack that
belongs only to the suite:

| Resource | E2E | The developer's own |
|---|---|---|
| Postgres database | `stagehand_e2e`, dropped and recreated each suite run (the script refuses any name not ending in `_e2e`) | `stagehand`, untouched |
| Redis | logical DB **13**, flushed each run (the script refuses any other index) | DB 0, untouched |
| Trace history | Postgres sink (`TRACE_STORAGE=postgres`) | ClickHouse, untouched |
| API | `127.0.0.1:8012` | 8000 |
| Web (Vite dev) | `localhost:5174` | 5173 |
| Workers | spawned by the suite; every PID tracked in `e2e/.stack/state.json` and killed in teardown | — |
| Model calls | deterministic mock provider (`MODEL_PROVIDER=mock`) | — |

**Environment:**

- Environment variables override `.env`, so the developer's `.env` is read
  but not changed.
- Leases are short (4 s), so recovery happens within seconds.
- Auth rate limits are raised, because many accounts are created. The rate
  limits themselves are covered by API tests.

**Deterministic behaviour per node** uses mock-only agent config keys. They
are honoured only by the mock provider:

- `mockPlan`: scripted tool calls (Phase 16);
- `forceFailure` and `failTimes`;
- `mockDelayMs`: a slow, abortable call (Phase 23).

**No fixed sleeps.** Every wait is an observable condition:

- an element or attribute, e.g. `data-status` on canvas nodes or `run-status`
  on the run page;
- a process exit;
- a log line ("consuming stream");
- an HTTP readiness check.

**On failure:** a screenshot and a Playwright trace are kept (`e2e/.results`),
and service logs are in `e2e/.stack/logs`. CI uploads all three.

## Coverage

| Scenario | Spec | What is asserted in the browser |
|---|---|---|
| Account creation, sign-in, sign-out | `auth` @smoke | sign-up form → dashboard; reload restores the session from the refresh cookie; sign-out returns to the public site; protected routes redirect; a wrong password shows an error |
| Workflow creation, editing, validation, versions | `builder` @smoke | nodes added from the sidebar, edges drawn by dragging handles; client validation (name, nodes, unconnected); server validation (a cycle); edit → `v2` |
| Execution, live trace, parallel execution | `run-live` @smoke | both branches observed `running` at once; "2 branches running"; run page streams to completion without refresh; summary peak parallel = 2 |
| Dynamic agent tool calling | `agent-tools` | an allowed tool completes; a tool outside the allowlist is rejected and never runs; node detail lists agent steps and tool outcomes |
| Conditional routing | `routing` @smoke | taken and not-taken edges on the canvas; skipped node; "took refund … other did not match"; a different input takes the other branch |
| Budget termination | `budget-cancel` | run cost limit set in the builder; "Stopped: the cost budget was exceeded at node writer"; no model call |
| Run cancellation | `budget-cancel` | a 60 s model call cancelled; the run is `cancelled` in under 20 s (about 2 s measured); explanation names the abort |
| Worker recovery | `recovery` | a worker armed with `STAGEHAND_FAULTS=after_checkpoint:exit@1` dies with exit code 137; a new worker takes over; "Recovered on attempt 2 … reused N completed checkpoints" |
| Reconciliation | `reconciliation` | paused with the reason; "It happened" form pre-filled from the output schema; an incomplete result is refused (422 shown); resume → completed with `tool_receipt_reused` |
| Evaluation results | `analysis` | LLM judge without `JUDGE_MODEL` shows the server's reason; latency and cost evals produce scores |
| Model routing statistics | `analysis` | the evaluated adaptive decision appears on the Routing page |
| Replay, run comparison | `analysis` | replay is linked to the original; the diff page shows node and event comparisons |
| Tenant isolation | `access` @smoke | another account sees no foreign workflow or run; direct URLs show "not found" |
| Administrative access | `access` | ops queue and workers are hidden for users and shown after `python -m app.cli set-role … admin`; an admin still cannot open another tenant's run |
| Real model (optional) | `real-model` | with `E2E_REAL_MODEL`, a browser-started run uses the local model and reports its usage |
| Security headers and CSP (Phase 27) | `security` @smoke | CSP and headers on the production build; no CSP violation across the canvas, a live run and the analysis pages |
| Landing page (Phase 30) | `redesign` @smoke | hero heading and its "illustration" label; the online routing result shown with always-strong higher; axe clean |
| App shell, dashboard, command palette (Phases 29, 31) | `redesign` @smoke | health pills on every page; ⌘K opens the palette and navigates; axe clean |
| Builder interactions (Phase 32) | `redesign` @smoke | drag from the palette onto the canvas; number-key node creation; live issue count; `?` shortcut sheet; ⌘S save; axe clean (canvas excluded) |
| Builder versions (Phase 32) | `redesign` | a 4-node v2 saved; loading v1 restores 3 nodes and marks the canvas Modified |
| Run debugger (Phase 33) | `redesign` @smoke | execution graph with 3 completed nodes; model call table; section nav scrolls to the timeline; clicking a graph node opens its detail; axe clean |
| Routing page (Phase 34) | `redesign` | the findings state that no learner beat always-strong (0.844); providers listed; the UCB explainer shows mean + bonus for a chosen step; axe clean |
| Demonstrations (Phase 35) | `redesign` @smoke | the recorded crash demo is labelled with its date; the budget demo creates a run that stops with "budget exhausted"; axe clean |
| Mobile (Phase 36) | `redesign` | at 390 px, landing, sign-in and five app pages do not scroll sideways; the navigation drawer works |
| Reduced motion (Phase 36) | `redesign` | with `prefers-reduced-motion`, no animation longer than 50 ms runs on the landing page |
| Release screenshots (Phase 37) | `screenshots` (skipped unless `SCREENSHOTS=1`) | captures every redesigned page to `docs/release/screenshots/` |

**Results on this machine** (Apple M3 Pro, installed Chrome):

- **Full suite:** 13 passed, 1 skipped (the real-model test), about 56 s
  including stack start-up, two consecutive runs.
- **Timing-sensitive specs** (live/parallel, budget/cancel, recovery,
  reconciliation): 30 of 30 passed with `--repeat-each=5`.
- **Real-model smoke:** passed with `qwen2.5:0.5b`.
- **Smoke subset:** 6 passed in 50 s.

## Defects the browser tests found (fixed in Phase 23)

- **Unusable reconciliation.**
  - "It happened" stored a placeholder result; the resumed run then failed
    output validation.
  - The API now validates the observed result (422), and the UI collects it.
- **"Run eval" always failed without a judge model.**
  - It always requested `llm_as_judge`, and the generic error hid the reason.
  - Evaluators are now selectable (judge opt-in), and the server's message is
    shown.
- **Sign-out landed on `/signin`** instead of the public site. The route guard
  redirected first.
- **Builder config labels** were not associated with their inputs (screen
  readers could not name them).
- **A dead "Max cost (USD)" agent field.**
  - The engine never read it.
  - It was replaced by a real per-run cost limit in the builder (`run_config`).

**Noted, not changed:**

- the header's API/DB status reads "Unknown" until the Dashboard is visited;
- the "Saved" indicator disappears after the first save of a new workflow
  (the page reloads it).

## CI

The `e2e-smoke` job in `.github/workflows/ci.yml`:

- runs the @smoke subset with Playwright's Chromium against Postgres and Redis
  service containers;
- installs Chromium with `npx playwright install --with-deps chromium`;
- uploads screenshots, traces, and service logs on failure.

`scripts/ci_local.sh` runs the smoke suite when `E2E=1`.

**Status:** the job is written, not yet run on GitHub. Pushing requires
authorization. Locally the same smoke suite passes with Chrome; Playwright's
Chromium was not downloaded here.

## Limits

- One browser engine: Chrome/Chromium.
- One shared stack, so tests run serially (`workers: 1`). That is deliberate:
  they start and kill real worker processes.
- Mock inference covers behaviour, not model quality. The real-model test is
  a smoke check only.
- Visual layout is asserted through structure and text, not pixel snapshots.
