# Design review: the premium UI and motion refinement

Evidence for the frontend redesign done on 2026-12-02 on branch
`enhancement-iii`, starting from commit `54d9fb9`. Every image here is a
screenshot or recording of the running application; none is a mockup.

| File | What it holds |
|---|---|
| [reference-analysis.md](reference-analysis.md) | What each supplied reference shows, which principles were adopted, where they landed, and what was left out. Ends with the final design direction. |
| [motion.md](motion.md) | How the animations are built and what real event drives each one |
| [validation.md](validation.md) | Test results, accessibility, performance against the earlier baseline, regressions found and fixed, remaining limitations |
| `before/` | 16 pages at 1600, 1280 and 390 px, taken before any change |
| `after/` | The same 16 pages at the same three sizes, after |
| `recordings/` | Landing-page animation and a real workflow run, as video and stills |
| `evidence/` | Raw measurement files (performance before and after, accessibility sweep, large-trace audit) |
| [HANDOFF.md](HANDOFF.md) | Working notes kept during the redesign |
| `../design-references/` | The seven supplied reference images, unmodified. Development branch only: they are other parties' work and are not in the public release ([asset-inventory.md](../release/asset-inventory.md)) |

The screenshots were taken signed in as the local demo account, whose runs
used local Ollama models (`qwen2.5:0.5b`, `qwen2.5:3b`).

## What changed, page by page

| Page | Before | After |
|---|---|---|
| Landing | A centred hero over a plain background with a small animated diagram; feature sections as uniform cards | A framed grid with one prismatic light; a larger runtime illustration with typed nodes, a worker lease lane, model chips and a tagged event stream; verified results with their conditions; a bento of feature panels, each with its own diagram; tabs of real product screenshots; an architecture rail |
| Sign in, sign up | A single centred card | The form beside a panel that says what the product is, with a sample graph |
| App shell | Uppercase group labels, a tall header | "New workflow" and search at the top of the sidebar, sentence-case groups, a compact header with one joined health pill |
| Dashboard | Five separate stat cards above stacked panels; no picture of any actual run | A command center: one band of headline numbers, the latest run drawn as its graph with its steps, executions over time, an outcomes ring, runtime health with the configured models, model latency |
| Workflows, templates | Full-width text rows | Cards with a thumbnail drawn from each workflow's real graph |
| Builder | Grey nodes distinguished by a small icon; plain edges; a browser-default select | Typed node headers in one colour per kind with index numbers; status, latency, chosen model, fallback and retries on the node; edges that carry packets while their target runs; branch labels; a kind-tinted inspector; a right-click menu |
| Run debugger | Node bars in one colour; an event list of plain text rows; raw JSON | A waterfall on one time axis with kind badges and a row per model and tool call; tagged events with request and response arrows; syntax-coloured JSON with copy |
| Run comparison | Tiles and a table | Adds paired latency bars per node on one scale |
| Routing | Tables of policy results | Adds a quality-against-latency chart of every policy, with a sentence computed from the data stating how the best learner compares with always-strong |
| Operations, usage, settings, demos | Stacked cards | One header pattern; totals in one band; an hourly column chart with fixed-width columns |

Side by side, at 1600 px:

| | Before | After |
|---|---|---|
| Landing | ![](before/desktop-landing.jpg) | ![](after/desktop-landing.jpg) |
| Dashboard | ![](before/desktop-dashboard.jpg) | ![](after/desktop-dashboard.jpg) |
| Builder | ![](before/desktop-builder.jpg) | ![](after/desktop-builder.jpg) |
| Run debugger | ![](before/desktop-run-debugger.jpg) | ![](after/desktop-run-debugger.jpg) |
| Routing | ![](before/desktop-routing.jpg) | ![](after/desktop-routing.jpg) |
| Run comparison | ![](before/desktop-run-diff.jpg) | ![](after/desktop-run-diff.jpg) |
| Workflows | ![](before/desktop-workflows.jpg) | ![](after/desktop-workflows.jpg) |
| Sign in | ![](before/desktop-signin.jpg) | ![](after/desktop-signin.jpg) |

At 390 px:

| | Before | After |
|---|---|---|
| Landing | ![](before/mobile-landing.jpg) | ![](after/mobile-landing.jpg) |
| Dashboard | ![](before/mobile-dashboard.jpg) | ![](after/mobile-dashboard.jpg) |
| Run debugger | ![](before/mobile-run-debugger.jpg) | ![](after/mobile-run-debugger.jpg) |

The remaining pages and the 1280 px set are in `before/` and `after/` under
the same names (`desktop-`, `laptop-`, `mobile-` plus the page).

## Recordings

| File | What it shows |
|---|---|
| `recordings/landing-hero.webm` | The landing page: the hero illustration playing through its stages, then a scroll through every section |
| `recordings/workflow-execution.webm` | The Support Incident Triage workflow run from the builder on local Ollama models, then the same run opened in the debugger |
| `recordings/workflow-execution-running.jpg` | A frame during the run: the classifier is running, packets on its incoming edge, the routing decision in the live trace |
| `recordings/workflow-execution-finished.jpg` | The finished run: the taken branch in green, the two untaken branches dimmed, latencies on the nodes |
| `recordings/workflow-execution-debugger.jpg` | That run's waterfall in the debugger |

![](recordings/workflow-execution-running.jpg)
![](recordings/workflow-execution-finished.jpg)
![](recordings/workflow-execution-debugger.jpg)

To reproduce them on a running stack:

```bash
cd apps/web
node scripts/inspect-ui.mjs --out <dir> --email <account> --password <pw>      # screenshots at three sizes
node scripts/record-evidence.mjs --out <dir> --email <account> --password <pw> --workflow <id>
node scripts/a11y-sweep.mjs --out <file.json> --email <account> --password <pw>
```

## What the interface does not claim

- The landing page shows four measured results, each with its conditions and
  source file. There are no customer logos, testimonials or usage figures.
- The routing page and the landing page both state that, with real local
  inference, no learning policy beat always-strong on reward (0.826 against
  0.844).
- Local-model timings on the landing page are labelled as one short
  generation each, not a benchmark.
- The dashboard shows only what the API returns. Platform-wide queue and
  worker figures remain visible to administrators only.
