# Validation of the multimodal interface refinement

Run on 2026-12-03 on the development machine (M3 Pro, 18 GB), which was shared
with two other projects. Every browser run and every model call went through
the shared lock (`/tmp/ai-dev-resource-locks/`), with one Playwright worker.

## Summary

| Check | Result |
|---|---|
| Unit tests (`npm test`) | 116 passed in 22 files (90 before this pass; 26 added) |
| Type checking (`tsc --noEmit`, and the e2e project) | clean |
| Production build | passes |
| Browser suite on the isolated mock stack (`npx playwright test`) | 39 passed, 0 failed, 5 skipped (the skipped ones are opt-in: real models and performance; both were then run separately, below) |
| Real local models through the browser (`e2e:real-multimodal`) | 1 passed (vision, retrieval, documents, speech; 1.9 min) |
| Accessibility, every page (axe, WCAG 2.1 A and AA) | 0 violations on 32 page and width combinations |
| Accessibility, opened dialogs and detail panels | 0 violations on 18 state and width combinations |
| Responsive (1600, 1280, 390 px) | no sideways scroll and no console errors on 38 captures |
| Reduced motion | same pages captured with `prefers-reduced-motion`: no errors. The existing browser test of the hero under reduced motion passes; the new animations are gated the same way (`motion-safe:` classes, `useReducedMotion` for SVG motion) |
| Frontend performance | frame times unchanged; no long tasks; entry bundle +2.1 kB gzipped |

No assertion was removed or loosened. The first run of
`e2e/multimodal.spec.ts` failed two tests, both caused by this pass: a fieldset
legend had been renamed, and a new empty-state heading also matched "Files".
The interface was changed back to satisfy the existing assertions (commit
`05914d7`); the tests were not.

## What was added to the tests

- Unit tests for the new logic: data kinds and step compatibility
  (`mediaGraph.test.ts`), media activity in the trace reducer
  (`runTrace.test.ts`, `liveRun.test.ts`), file search, sort and retention
  (`files.test.ts`), quota reset time (`quota.test.ts`), evidence location
  (`MediaOutputView.test.ts`), files of a run (`RunFiles.test.ts`).
- `e2e/multimodal.spec.ts`: the library summary, search, cancelling and then
  confirming a delete in the styled dialog, the "emulator-tested" label on a
  provider, revoking a key through its confirmation.
- `e2e/redesign.spec.ts`: the Demos page's provenance legend, the dated
  multimodal recording, "no sample call ships", "not a paid provider".
- `scripts/a11y-states.mjs`: axe on the states the page sweep does not open
  (file details, delete and revoke confirmations, empty search, the run-files
  dialog, a document step's inspector, document and transcript detail in the
  debugger).

## Journeys checked in a browser

**Multimodal developer journey** (real models, dev stack): upload files; open
the document template; see what each step reads and produces and the
capability check; attach a file by name; run; watch the step scan, list its
file and report "1/1 pages, ocr"; open the run; read each field against its
page. Recorded in
[`recordings/document-workflow.webm`](recordings/document-workflow.webm)
(stills beside it). The visual-triage and cross-modal workflows were each run
once on the local vision model (12.4 s each) and are in the after-captures.

**Own-key configuration journey** (no paid provider):

- On the mock stack (`e2e/multimodal.spec.ts`): add a key, confirm it is never
  shown again and never stored in the browser, see the provider labelled
  emulator-tested, revoke it through the confirmation, see "key wiped".
- On the dev stack: a connection to a local OpenAI-compatible endpoint
  (Ollama `/v1`) was created and its connection test passed ("connected").
  This is the only provider path verified against a live endpoint.
- The provider adapters themselves are covered by the worker's emulator tests
  (`apps/worker/tests/test_byok.py`), which this pass did not change or re-run.

## Performance

Entry bundle, built from the baseline commit and from the final tree on the
same machine:

| | Entry chunk | Gzipped | Canvas chunk (lazy) | Landing sections (lazy) | CSS gzipped |
|---|---|---|---|---|---|
| Before (`ddbfbbc`) | 285.3 kB | 92.6 kB | 187.7 kB | 28.8 kB | 18.2 kB |
| After | 292.0 kB | 94.7 kB | 194.0 kB | 42.9 kB | 19.5 kB |

No dependency was added. The growth is the shared data-kind vocabulary, the
media node cards and the landing page's multimodal section, which loads after
first paint.

`PERF=1 npx playwright test perf` (production build, no throttling, one cold
load per route; `docs/release/evidence/frontend_perf.json`):

| Route | FCP | LCP | JS transferred | Long tasks |
|---|---|---|---|---|
| Landing | 232 ms | 232 ms | 105 kB | 0 |
| Sign in | 84 ms | 84 ms | 92 kB | 0 |
| Dashboard | 60 ms | 92 ms | 68 kB | 0 |
| Run debugger | 40 ms | 108 ms | 34 kB | 0 |
| Builder, 100 nodes | 44 ms | 60 ms | 31 kB | 0 |

- Hero animation: p95 frame 16.8 ms, none over 33 ms. Panning a 100-node
  canvas: p95 16.8 ms, none over 33 ms. Selecting a node to an open inspector:
  39 ms.
- The previous recorded run (2 December, before the multimodal features
  existed) had the landing page at 320 ms and 88 kB. These are single loads
  on a busy machine: two runs today gave 436 ms and 232 ms for the landing
  page, so differences of this size are noise. The transferred size is
  stable and is the real change: +17 kB on the landing page.

## Deferred or not done

- **Recordings of the audio, vision and cross-modal workflows.** Only the
  document workflow was recorded. The others ran and are in the screenshots.
- **Worker and API test suites, and backend benchmarks.** Not re-run: no
  backend file changed in this pass.
- **Real-model text specs** (`e2e:real-text`). Not re-run; this pass did not
  touch what they cover beyond the shared node card, which the mock suite
  and the real multimodal spec exercise.
- **Paid providers.** No request was sent to OpenAI, Anthropic or Gemini.
  Their adapters remain emulator-tested only.
- **Screenshots were not individually re-reviewed for personal data.** They
  come from throwaway accounts on synthetic data.

One tool was installed: Playwright's ffmpeg build (1.4 MB download into
Playwright's own cache), needed to write the recording.
