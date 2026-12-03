# Design refinement: handoff

Persistent resume point for the premium UI/UX and motion refinement
(2026-12-02, branch `enhancement-iii`, started from `54d9fb9`). Read this
first after a context compaction; do not restart completed work.

Rules: frontend only (smallest justified backend fix if the UI exposes a real
defect); no push, merge or deploy; leave the dev stack and Ollama running
(`scripts/dev_stack.sh status`); do not modify `docs/design-references/`; no
theatrical imagery; no fictional metrics; adaptive routing scored below
always-strong online (0.826 against 0.844) and that stays visible.

Demo account: `demo@stagehand.local` / `stagehand-demo-123` (local only).
Demo workflows: calculator `3e24aebb-0b38-4ad3-a255-7c82c2d60d57`, triage
`29c4c4bd-9c40-43b1-af76-068651251c25`.

## Status: complete

| Area | Status | Commit |
|---|---|---|
| References inspected; before screenshots | done | `before/`, `reference-analysis.md` |
| Tokens, shared primitives, shell, landing, dashboard, builder | done | d4deaf4 |
| Backend defect found by the dashboard (ClickHouse sessions) | fixed | 6ed1dd9 |
| Run debugger: waterfall, tagged events, JSON view | done | bd7c6a0 |
| Model intelligence: quality against latency chart | done | 575c480 |
| Workflows, templates, runs, comparison, auth, other pages | done | bb65a67 |
| Landing: real previews, lazy sections, phone fixes | done | b42d6a7 |
| Reference images committed unmodified | done | 42a1268 |
| Builder context menu, 1280 px fixes, chart motion | done | e0c2416 |
| Accessibility sweep and fixes | done | 4dba370 |
| Debugger sticky bar, large-trace cost, recordings script | done | 89b0036 |
| Evidence and documentation | done | the commit after 89b0036 |

## Key decisions

- Direction "Deep Field": see `reference-analysis.md`.
- Kind colours: `.kind-*` classes set `--kind`; use `text-kind`, `bg-kind/15`.
  State colours never signal kind, and the reverse.
- Edges: `features/builder/FlowEdge.tsx` is the `default` edge type; packets
  only while the target node is running.
- Below-the-fold landing sections are a lazy chunk
  (`features/public/landing/Sections.tsx`) to hold the entry bundle near the
  286.6 kB baseline (final 289.6 kB).
- Empty builder inspector is hidden below 1536 px to give the canvas room.
- Waterfall call rows are off by default above 4,000 events, and spans are
  only paired while they are shown.
- The dev server must be restarted after `tailwind.config.js` changes
  (`kill $(cat .run/web.pid)`; `scripts/dev_stack.sh start`). The API does not
  reload either.
- The app shell's `<main>` scrolls, not the document: full-page screenshots
  of app pages need a tall viewport.

## Tools

- `apps/web/scripts/shot.mjs <route> <out.png> [--auth] [--full] [--w] [--h]`
- `apps/web/scripts/inspect-ui.mjs --out <dir> --email … --password …`
- `apps/web/scripts/a11y-sweep.mjs --out <file.json> --email … --password …`
- `apps/web/scripts/record-evidence.mjs --out <dir> --email … --password … --workflow <id>`
- `apps/web/scripts/capture-previews.mjs --email … --password … [--run <id>] [--select <node>]`
  (the landing page's product screenshots)

## Test results

See `validation.md`. Run the full browser suite without `E2E_REAL_MODEL`, and
the real-model specs with it, as two commands.

## Known defects

None open from this work. Limitations are listed at the end of
`validation.md`. Audit entries: A-P39-1 to A-P39-4 in
`docs/audit/IMPLEMENTATION_AUDIT.md`.

## Exact next task

None. If the work is picked up again, candidates are a light theme, a pixel
visual-regression suite, and a recorded crash-recovery run in the new design.
