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
| Tokens / shared primitives | pending |
| App shell (sidebar, header, palette) | pending |
| Landing page | pending |
| Dashboard | pending |
| Builder | pending |
| Run debugger, diff | pending |
| Routing / evals | pending |
| Other pages (runs, workflows, templates, ops, usage, settings, demos, auth) | pending |
| Motion system | pending |
| Validation (unit, type, build, e2e, a11y, perf) | pending |
| Evidence in docs/design-review | pending |

## Modified files

(none yet)

## Known defects

- Dashboard: React "two children with the same key" warning (found in the
  before inspection; pre-existing).

## Exact next task

Retune tokens in `apps/web/src/index.css` + `tailwind.config.js`.
