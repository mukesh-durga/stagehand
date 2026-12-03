# Design refinement: handoff

Persistent resume point for the premium UI/UX and motion refinement
(started 2026-12-02 from `enhancement-iii` @ 54d9fb9). Read this first after
a context compaction; do not restart completed work.

Rules: frontend only; no push/merge/deploy; leave the dev stack and Ollama
running (`scripts/dev_stack.sh status`); do not touch `docs/design-references/`
originals; no theatrical imagery; no fictional metrics; adaptive routing
scored below always-strong online (0.826 vs 0.844) and that stays visible.
Baseline main bundle: 286.6 kB (90.8 kB gzipped).

Demo account: `demo@stagehand.local` / `stagehand-demo-123`.
Before screenshots: `docs/design-review/before/` (16 pages x 3 sizes).
Inspection: `node apps/web/scripts/inspect-ui.mjs --out <dir> --email … --password …`.

## Design direction ("Deep Field")

See `reference-analysis.md`. In short:
- Ink-blue surfaces (hue ~228), blue-tinted hairlines, one controlled
  aurora per page (violet -> blue -> cyan), no glow on every element.
- Node-type colour code used everywhere (builder, palette, trace, landing):
  input = teal, agent = violet, tool = amber, router = rose, output = sky.
- Typed node headers with index numbers (ref 23); waterfall trace with kind
  badges (ref 24); command-center dashboard with sparkline KPIs, live-run
  stepper, routing donut (ref 25); Linear-style grouped rows (ref 22);
  Vercel-style grid frame + prismatic light on the landing page (ref 21).

## Status

| Area | Status |
|---|---|
| References inspected, before screenshots | done |
| Tokens / shared primitives | done (commit d4deaf4) |
| App shell (sidebar, header, palette) | done (d4deaf4) |
| Landing page | done except product previews: capture `public/previews/{debugger,builder,dashboard}.jpg` (1600x1000) once the app pages are final |
| Dashboard | done (d4deaf4) |
| Builder | nodes, edges, palette, inspector, top bar done (d4deaf4); LiveTracePanel badges pending |
| Run debugger, diff | pending: waterfall timeline with kind badges (ref 24) |
| Routing / evals | pending |
| Other pages (runs, workflows, templates, ops, usage, settings, demos, auth) | pending (they inherit tokens/panel) |
| Motion system | packets, reveals, pop-in, sweep done; chart/dialog transitions pending |
| Validation (unit, type, build, e2e, a11y, perf) | unit 75 pass at d4deaf4; e2e not yet re-run |
| Evidence in docs/design-review | pending (before shots are in `before/`, untracked PNG: convert to JPEG) |

## Key decisions

- Kind colours: `.kind-*` classes set `--kind`; use `text-kind`, `bg-kind/15`.
- Edges: `features/builder/FlowEdge.tsx` registered as the `default` edge type.
- Tools: `apps/web/scripts/shot.mjs <route> <out.png> [--auth] [--full]`;
  scratch `liverun.mjs` drives a real run in the builder.
- Dev server must be restarted after `tailwind.config.js` changes
  (`kill $(cat .run/web.pid)`; `scripts/dev_stack.sh start`).
- Demo workflows: calculator `3e24aebb-0b38-4ad3-a255-7c82c2d60d57`,
  triage `29c4c4bd-9c40-43b1-af76-068651251c25`.

## Modified files

See `git diff 54d9fb9 --stat`.

## Known defects

- Dashboard: React "two children with the same key" warning (found in the
  before inspection; pre-existing).

## Exact next task

Run debugger: rebuild `features/runs/TraceTimeline.tsx` as a waterfall, then RunDetailPage header.
