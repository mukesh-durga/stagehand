# Validation

Everything below was run on 2026-12-02 on one Apple M3 Pro laptop, on the
final commits of the redesign. Raw files are in `evidence/`.

## Tests

| Check | Command | Result |
|---|---|---|
| Frontend unit tests | `npm test` | 79 passed (13 files) |
| Type check, app | `npx tsc --noEmit` | clean |
| Type check, browser tests | `npm run typecheck:e2e` | clean |
| Production build | `npm run build` | succeeds |
| Browser end-to-end, isolated stack, mock provider | `npx playwright test` | 33 passed, 5 skipped (opt-in: three real-model tests, the performance measurement, the screenshot capture) |
| Browser tests on a real local model | `E2E_REAL_MODEL=qwen2.5:0.5b npx playwright test real-model journey` | 3 passed (the 23-step developer journey, a run with real usage, an agent that decides to call a tool) |
| API tests (one backend line changed) | `pytest` in `apps/api` | 350 passed |
| API lint | `ruff check` in `apps/api` | clean |

The web app has no separate lint step; the TypeScript compiler in strict mode
is its static check.

The end-to-end suite covers the redesigned landing page, sign-in on a phone,
the shell and command palette, the mobile drawer, the builder (palette drag,
shortcuts, the new right-click menu, saving, versions), a live run with a
dropped WebSocket, the debugger, routing, demos, recovery, reconciliation,
budgets, cancellation, access control and session refresh.

Do not run the whole suite with `E2E_REAL_MODEL` set: that flag enables the
local judge, and `analysis.spec.ts` asserts the message shown when no judge
is configured. Run the two commands above separately.

## Accessibility

`apps/web/scripts/a11y-sweep.mjs` runs axe-core (WCAG 2.1 A and AA rules) on
15 pages at 1600 px and 390 px after their entrance animations have finished.

| | Pages with violations |
|---|---|
| First sweep | 7 of 30 (unfocusable scroll regions; one invalid definition list) |
| After fixes (`evidence/accessibility.json`) | 0 of 30 |

The end-to-end suite also runs axe on the landing page, sign-in, the builder
and the debugger, and fails on any serious or critical violation.

Token contrast, computed with the WCAG relative-luminance formula, is in
`docs/design-system.md`. The lowest text pair in use is the destructive
colour on its own tint at 4.6:1.

Keyboard: the new canvas menu takes focus when it opens, moves with the arrow
keys, activates with Enter and closes with Escape. Scrollable tables and code
blocks can be focused and scrolled.

## Reduced motion

With `prefers-reduced-motion: reduce`, durations collapse to 1 ms, edge
packets are not rendered, scroll-revealed sections are visible from the start
and the hero shows its final stage. `redesign.spec.ts` ("reduced motion: the
hero shows its final state without animating") asserts that no animation
longer than 50 ms is running.

## Responsive layout

`apps/web/scripts/inspect-ui.mjs` loads 16 pages at 1600, 1280 and 390 px and
reports horizontal page overflow, clipped text, console errors and failed
requests.

| | Page and size combinations with findings |
|---|---|
| Final run | 0 of 48 |

Each 1280 px screenshot was also reviewed by eye, which is how the squeezed
builder canvas, the wrapping comparison tiles and the oversized operations
chart were found (audit A-P39-4).

## Performance against the earlier baseline

### Initial JavaScript

| | Entry chunk | Gzipped |
|---|---|---|
| Baseline (before the redesign) | 286.6 kB | 90.8 kB |
| First build of the redesign | 318.6 kB | 98.9 kB |
| Final | 289.6 kB | 91.4 kB |

The first build put the whole landing page in the entry chunk. The sections
below the hero now load as their own chunk (29.0 kB, 9.0 kB gzipped) right
after first paint, so signed-in pages no longer pay for them. The entry chunk
ends 3.0 kB (1%) above the baseline: that is the larger hero illustration.
The stylesheet grew from 13 to 17 kB gzipped. React Flow stays in its own
lazy chunk (190.4 kB, 61.9 kB gzipped), as before.

### Page loads

`PERF=1 npx playwright test e2e/perf.spec.ts`: production build served by
`vite preview`, no throttling, one cold load per route
(`evidence/frontend_perf_before.json`, `frontend_perf_after.json`).

| Route | FCP before | FCP after | LCP before | LCP after | JS transferred |
|---|---|---|---|---|---|
| Landing | 320 ms | 364 ms | 320 ms | 364 ms | 88 → 99 kB |
| Sign in | not recorded | 108 ms | not recorded | 108 ms | 88 → 89 kB |
| Dashboard | 56 ms | 56 ms | 88 ms | 88 ms | 3 → 6 kB |
| Run debugger | 44 ms | 60 ms | 112 ms | 636 ms | 87 → 26 kB |
| Builder, 100 nodes | 44 ms | 44 ms | 72 ms | 132 ms | 84 → 22 kB |

No load had a long task, before or after.

**The run debugger's LCP was investigated.** The largest element on that page
is now a value in the metrics band, which paints when the run's API response
arrives; before, it was the title. Three further loads of the same page on
the same build gave 308, 104 and 140 ms; in each, the paint came one frame
after the `/runs/{id}` response. The 636 ms sample was the first request
after the test stack started. So the figure tracks API response time, not
rendering, and one sample per route is too few to compare. That limit applies
to every row of this table.

The debugger and builder transfer less JavaScript than before because the
dashboard now shows a run graph, so React Flow is already cached when those
pages open in the same session. A first visit straight to either page still
loads it.

The landing page transfers 11 kB more JavaScript (the lazy sections chunk)
and three product screenshots of 120 to 145 kB each, which load lazily when
the preview section nears the viewport.

### Animation and interaction

| Measure | Before | After |
|---|---|---|
| Landing hero, 3 s of frames | p95 16.7 ms, 0 frames over 33 ms | p95 16.8 ms, 0 over 33 ms |
| Panning a 100-node canvas | p95 16.7 ms, 0 over 33 ms | p95 16.8 ms, 0 over 33 ms |
| Click a node to inspector ready | 33 ms | 83 ms |

The inspector is now remounted per node so it can slide in, which accounts
for the extra time; it is one sample and stays under 100 ms.

### Large traces

`npx vite-node scripts/trace-scale.tsx` renders synthetic traces in Node (not
a browser; markup cost only). `evidence/trace_scale_before.json` and
`trace_scale_after.json`.

| | 20,000 events | 100,000 events |
|---|---|---|
| Paged event list (200 rows), before | 3.3 ms, 91 kB | 2.5 ms, 91 kB |
| Paged event list, after | about 7 ms, 191 kB | about 9 ms, 191 kB |
| Waterfall (400 lanes), before | 3.2 ms, 152 kB | 3.5 ms, 152 kB |
| Waterfall, after | about 7 ms, 375 kB | about 9 ms, 375 kB |
| Pairing calls into spans (new) | 7 ms | 41 ms |

Rows carry more markup now (tags, a time axis, call rows), so rendering costs
two to three times as much, and stays bounded because the list is paged and
the waterfall is capped. Pairing calls walks the whole trace; at 100,000
events that would have run on every frame of a live run, so it now runs only
while call rows are shown, and they are off by default above 4,000 events.

## Regressions found and fixed during this work

| What | How it was found | Fix |
|---|---|---|
| HTTP 500 when two ClickHouse reads overlapped (backend, audit A-P39-1) | Browser console on the new dashboard, which asks for the overview and a trace together | One-line client option, with a test |
| Entry chunk grew by 32 kB | Build output against the baseline | Lazy-loaded landing sections |
| Span pairing on every frame for very large traces | `trace-scale.tsx` | Only while call rows are shown |
| Landing page overflowed sideways on phones | `inspect-ui.mjs` | Grid items may shrink; the diagram scrolls inside its frame |
| Demo workflow nodes overlapped with the wider nodes | Screenshot of the builder | Node width kept near the old value; status moved into the header |
| The select lost its custom arrow | Screenshot of the builder | A CSS class instead of an arbitrary Tailwind value that `tailwind-merge` dropped |
| Accessibility: unfocusable scroll regions, invalid list (A-P39-2) | `a11y-sweep.mjs` | Regions take focus; valid markup |
| Section bar floated below the header in the debugger (A-P39-3) | Recording the debugger | Sticky offset cancels the container padding |
| A routing caption said every learner was faster than always-strong | Checking the sentence against the result rows | The sentence is now computed from the data |

Two end-to-end failures during the work were in the tests, not the app: axe
measured text while it was still fading in. The accessibility helper now
scrolls through the page and waits for animations to finish first, which also
means the landing page is checked with every section visible.

## Remaining limitations

- **Performance figures are single samples on one laptop** with no network or
  CPU throttling. They show there is no large regression; they do not predict
  a slow device or a real network.
- **The landing hero is an illustration.** It shows the event sequence the
  engine emits, with invented timings. It is labelled as such.
- **The recordings show short runs.** The demo workflows finish in one to
  four seconds on local models, so live motion is brief. A crash-recovery run
  is not recorded here, because it needs a worker to be killed; the earlier
  recordings in `docs/release/recordings` cover that.
- **Phone layouts are usable, not designed first.** The builder canvas works
  by touch, but building a workflow on a 390 px screen is cramped.
- **The 1280 px builder hides the empty inspector** to give the canvas room;
  it appears when a node is selected.
- **Only a dark theme exists.**
- **No visual regression suite.** Layout is checked by `inspect-ui.mjs`
  (overflow and clipping) and by reviewing screenshots, not by pixel diffs.
- **Screenshots of the Settings page show many sessions** because the
  inspection scripts sign in repeatedly as the demo account.
- **Adaptive routing still scores below always-strong online.** That is an
  engine result from the earlier experiment, shown as measured.
