# Multimodal and BYOK product experience refinement: tracker

Started 2026-12-03 from `ddbfbbc` on `enhancement-iii`. Frontend and
documentation only: no execution semantics, API or worker changes. Local
commits, one per phase; no push, merge or deploy.

**Resume point after a context compaction: the first row below that is not
"done".** Read this file, then `git log --oneline -15`.

## Standing rules (from the brief)

- Shared machine: Stagehand, Onboard.dev and Veylattice have equal priority.
  Browser suites and inference run under the `heavy` lock
  (`/usr/bin/python3 /tmp/ai-dev-resource-locks/lockctl.py run heavy stagehand "<op>" -- <cmd>`),
  Playwright workers = 1, no Docker/Colima/Ollama restarts, no prune, no new
  model downloads.
- Keep the Fable visual language (tokens, kinds, motion rules in
  `docs/design-system.md` and `docs/design-review/motion.md`). No new
  animation dependency. Live-run motion is driven by trace events only.
- Never show a stored key. No fake pricing, plans or Stripe. No claim of
  native audio understanding or cross-modal embeddings. Emulator-tested
  providers are labelled as such.
- Third-party design references (`docs/design-references/21`–`27`) stay
  local, are never used in app pages, and are not deleted.
- The macOS-voice speech samples are not to be published (internal checks
  only) until their redistribution rights are verified.
- Commits end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.

## Phases

| Phase | Scope | Status | Commit |
|---|---|---|---|
| 69 | Inspection: service check, baseline captures (`docs/design-review/multimodal-refinement/before`), findings | done | 0df3675 |
| 70 | Shared kit: modality vocabulary (icons, labels), `ConfirmDialog`, capability chips, motion additions | done | 12f95ea |
| 71 | Builder: media node cards, typed connections, compatibility feedback, run-files dialog | done | f47afdb |
| 72 | Files page: workspace layout, search, storage, retention, states | done | 8dfa723 |
| 73 | Models and providers: sections, capability matrix, connection cards | done | 342c845 |
| 74 | Usage and quota: who pays, reset, exhaustion actions | done | 5b9f28a |
| 75 | Run debugger: media outputs, evidence, transcript, retrieval, routing decisions | done | 032feca |
| 76 | Landing page: multimodal positioning, hero inputs, capability section | done | eaf8248 |
| 77 | Demos page: multimodal demonstrations with recorded evidence | done | 7cede2a |
| 78 | Public asset inventory | done | ea18954 |
| 79 | Final validation, screenshots, deliverables, handoff | done | 05914d7 + the commit that adds `validation.md` |

## Notes for resuming

- Review account: scratchpad `refine-account.txt` (+ `.state.json` with workflow and run ids). Seed script: scratchpad `seed_refine.py <account> <steps>` (steps: account files cred A C B D; B and D need the 3.2 GB vision model and are not run yet).
- Captures: `cd apps/web && node scripts/capture-multimodal.mjs --out <dir> --account <file> --state <file>.state.json [--only a,b] [--viewports desktop]`, always through the lock. `scripts/_zoom.mjs` is a local-only scratch helper (git-excluded).
- Unit tests: `npm --prefix apps/web test` (not `npx vitest run`, which also collects the Playwright specs).
- `e2e/multimodal.spec.ts` now passes (it first failed on two labels this pass had changed; the UI was changed back, see `validation.md`).
- Test anchors that must survive in the debugger (`e2e/real-multimodal.spec.ts`): node detail contains "image understanding: verified", "runbooks.pdf, page 2", "page 1", "whisper.cpp".
- Demos page recorded figures: `python3 apps/web/scripts/gen-demo-evidence.py` regenerates `recorded.ts` and `recordedMultimodal.ts`.
- All phases are done. Results: `docs/design-review/multimodal-refinement/README.md` and `validation.md`; assets: `docs/release/asset-inventory.md`.
- Opened-state accessibility: `node scripts/a11y-states.mjs --account <file> --state <file>.state.json`. Recording: `node scripts/record-multimodal.mjs` (needs Playwright's ffmpeg: `npx playwright install ffmpeg`, already installed on this machine).

## Environment notes

- Dev stack (`scripts/dev_stack.sh status`): API :8010, web :5173 (Vite dev,
  hot reload), 2 workers, `MODEL_PROVIDER=ollama`.
- Review account for captures: see the scratchpad file `refine-account.txt`
  (never commit or print the password).
- Capture script: `apps/web/scripts/shot.mjs`; sweep: `scripts/inspect-ui.mjs`.

## Findings (Phase 69)

Services at the start (verified, not assumed): Ollama 0.40.18 up with no
model loaded; API, Postgres, Redis, ClickHouse healthy; 2 workers; web 200.
Memory 33% free, swap 18.9 of 19.5 GB used, load 2.8. The dev stack's API
and workers were restarted once with `BYOK_ALLOW_LOOPBACK_ENDPOINTS=true`
(a self-hosted setting) so a key can point at the local Ollama `/v1`
endpoint; Ollama itself was not touched.

Review data: a new account with 12 uploaded files (the synthetic demo media
plus two text notes), the document-review and audio templates cloned, five
real runs (3 invoices, 2 calls; qwen2.5:3b, Tesseract, whisper.cpp) and one
provider key pointing at local Ollama `/v1` (tested: connected, 21 ms).
Vision runs (3.2 GB model) are deferred until memory allows.

| # | Surface | Finding |
|---|---|---|
| F1 | Builder nodes | The four media steps look the same apart from a small icon. A node does not say what it reads or what it produces, so a graph does not show where an image, a PDF or a call enters and what it becomes. The Input node does not show the files a run needs. |
| F2 | Builder edges | Edges carry only the colour of their source. Nothing marks a transcript, extracted fields or retrieved passages. |
| F3 | Builder inspector | Accepted file kinds are a sentence of help text. No indication whether a verified model or processor exists for the step. |
| F4 | Builder palette | Nine items overflow at 1000 px height: the last description is cut off. |
| F5 | Run-files dialog | One plain select per name; file kinds, previews and what each step accepts are text only. |
| F6 | Files | Generic card column (`max-w-5xl`), not the page pattern (`PageHeader`, `.segmented`, `EmptyState`, `ErrorState`). No search or sort, no storage or quota figure, no retention explanation, no expired state, no per-file upload progress, browser `confirm`. |
| F7 | Models and providers | One long column. Hosted, own-key, own-endpoint and self-hosted are not visibly separated. Capabilities are chips in a row, not aligned columns, so models cannot be compared. Processors are mixed with models. Nothing says which integrations were tested against an emulator only. Browser `confirm` for revoke and remove. |
| F8 | Usage | Meters are flat and ungrouped; the reset time has no countdown; the exhausted state links one option only; "who pays" is a table without an explanation of free, estimated and billed. "Backfill usage" is styled as the primary action. |
| F9 | Debugger | Media outputs are dense text: no page chip for evidence, no time axis for a transcript, no score bars for retrieval, no image beside a vision answer. The run page never shows the files the run read. Capability and resource decisions are plain key-value lines. |
| F10 | Landing | No mention of images, documents, speech, retrieval, BYOK or quotas. The hero shows one text request. |
| F11 | Demos | The four multimodal templates and the own-key scenario are not presented. Nothing distinguishes live runs, recordings, synthetic data and emulator-tested providers. |
| F12 | Motion | Uploads, artifact processing and media steps have no motion of their own. |
| F13 | Hosted model list | The shared Ollama also serves another project's model (`qwen2.5-coder:7b-instruct`); it appears as "available" with declared capabilities. Shown as reported; the page should make "declared, not used" readable. |

## Lock activity log

| Time (local) | Operation | Waited | Held |
|---|---|---|---|
| ~10:00 | seed: 3 document + 2 audio runs (qwen2.5:3b, Tesseract, whisper.cpp); 32% free before, 33% after | 0 s | ~20 s |
| ~10:00 | BYOK connection test against local Ollama `/v1` | 0 s | ~5 s |
| ~10:01 | baseline screenshots, one headless browser | waited for onboard-dev (`make check-web`) | ~2 min |
| phases 71–76 | per-page iteration captures (builder, files, providers, usage, debugger, landing), one headless browser each | several waits for onboard-dev `make` targets, none over a few minutes | 20–60 s each |
| ~10:40 | demos page captures (3 short runs); 35% free before | 0 s | ~30 s each |
| ~10:46 | production build | 0 s | ~10 s |
| ~10:47 | targeted browser specs (4 files, 1 worker) | 0 s | 1.2 min |
| ~10:50, ~11:02 | full mock browser suite with screenshots (1 worker), twice | 0 s | 2.7 min each |
| ~10:54 | axe sweep of every page, then of opened states | 0 s | ~1 min each |
| ~10:55 | two vision workflow runs on qwen2.5vl:3b (38% free before, 19% while the model was resident) | 0 s | ~30 s |
| ~10:57 | real-multimodal browser spec while the vision model was still loaded | 0 s | 2.0 min |
| ~10:59 | (no lock) unloaded only qwen2.5vl:3b with `keep_alive: 0`; 43% free after. Ollama was not restarted |  |  |
| ~11:00, ~11:05 | after-captures at three widths, plus a reduced-motion pass | 0 s | ~1.5 min |
| ~11:08 | baseline and current bundle builds, performance spec twice | 0 s | ~1 min |
| ~11:11 | one recorded document run (qwen2.5:3b, Tesseract) | 0 s | ~40 s |

## Deferred checks

See "Deferred or not done" in `docs/design-review/multimodal-refinement/validation.md`: recordings of the audio, vision and cross-modal workflows; worker and API suites and backend benchmarks (no backend change); real-model text specs; paid providers (never called).
