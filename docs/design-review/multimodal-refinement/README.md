# Multimodal and own-key interface refinement

The multimodal and bring-your-own-key screens were built quickly, as
engineering. This pass brings them up to the rest of the product's design
("Deep Field", [`docs/design-system.md`](../../design-system.md)) without
changing what the runtime does. No backend code changed.

- Baseline: [`before/`](before/) (captured at `ddbfbbc`, before any change).
- Result: [`after/`](after/) (same pages, same account, same data).
- Validation results: [`validation.md`](validation.md).
- A recording of one real run: [`recordings/document-workflow.webm`](recordings/document-workflow.webm).
- Both sets were captured by `apps/web/scripts/capture-multimodal.mjs` on the
  local dev stack, signed in as a throwaway review account that holds 12
  uploaded files, five real runs on local models (three invoices, two calls)
  and one provider connection to a local OpenAI-compatible endpoint.

## One idea carried through every page

Colour already has two jobs in Stagehand: what a step **is** (its kind) and
what **happened** to it (its state). Modality did not get a third colour.
An image, a PDF, a call, a transcript, extracted fields and retrieved
passages each have an icon and a word, and the same chip is used in the
builder, on Files, in the run debugger, on the landing page and in the
demos. A file can be followed from upload to answer by its chip.

## What changed, page by page

| Page | Before | After |
|---|---|---|
| Builder | Media steps were generic cards; nothing said what a step read or produced; a step with no capable model failed only at run time | Each media step has its own icon and a rail ("PDF → fields"); the Input node lists the files the workflow expects; edges leaving a media step carry a type badge; steps fed by media show what joins them; the inspector checks capability before you run and says who pays |
| Run-files dialog | A bare list of selects | One section per expected file with accepted types, a thumbnail of the chosen file, inline upload, and "N of M attached" |
| Live run on the canvas | Media steps looked like any running node | A scan line (vision, document) or level bars (transcribe) while the step runs; then the files it read and a one-line result; a "your key" marker when a call ran on your provider |
| Files | A flat list, browser `confirm()` for delete, no search, no storage view | A library: storage by type, today's upload quota, retention; search, filter and sort; cards with thumbnails, expiring and expired states; a details dialog with a PDF or audio preview; a styled delete confirmation; per-file upload progress with errors that stay until dismissed |
| Models and providers | One long page mixing hosted models, keys and self-hosting | Four lanes: Stagehand-hosted, your provider key, your own endpoint, self-hosted. A capability matrix (text, vision, documents, speech, embeddings, JSON, tools) for models and processors, with unavailable ones shown as unavailable. Each provider says how it was tested: emulator-tested, or verified live against a local endpoint. Connection cards with test, discovery, defaults, spend limits; keys are only ever shown as their last characters |
| Usage and quota | Meters without context | Meters grouped by who they apply to (hosted models, platform); time until reset; when a limit is reached, three plain options (wait, use your own key, self-host); a "who pays" explainer. Nothing implies that a key lifts platform limits |
| Run debugger | Media output as raw JSON | Document: pages read, each field with its page and the matched text highlighted, fields with no evidence, review reasons. Speech: a time axis of segments with playback. Retrieval: query and scored passages. Vision: the answer with the capability used. A files card for the run, a clear panel when a run stopped on quota, and routing decisions written as decisions. The raw JSON and the waterfall are still there |
| Landing | Text-only runtime positioning | The hero accepts text, image, PDF and audio; a new multimodal section with five illustrations and a real screenshot of document evidence; copy says exactly what is supported |
| Demos | Four text demonstrations | Five multimodal demonstrations with dated recordings, each labelled live, recording, synthetic data or emulator-tested |

## Side by side, at 1600 px

| | Before | After |
|---|---|---|
| Builder, document workflow | ![](before/desktop-builder-document.jpg) | ![](after/desktop-builder-document.jpg) |
| Builder, inspector | ![](before/desktop-builder-document-inspector.jpg) | ![](after/desktop-builder-document-inspector.jpg) |
| Run-files dialog | ![](before/desktop-builder-run-files.jpg) | ![](after/desktop-builder-run-files.jpg) |
| Files | ![](before/desktop-files.jpg) | ![](after/desktop-files.jpg) |
| Models and providers | ![](before/desktop-providers.jpg) | ![](after/desktop-providers.jpg) |
| Usage | ![](before/desktop-usage.jpg) | ![](after/desktop-usage.jpg) |
| Run debugger, document step | ![](before/desktop-run-document-node.jpg) | ![](after/desktop-run-document-node.jpg) |
| Run debugger, audio step | ![](before/desktop-run-audio-node.jpg) | ![](after/desktop-run-audio-node.jpg) |
| Landing | ![](before/desktop-landing.jpg) | ![](after/desktop-landing.jpg) |
| Demos | ![](before/desktop-demos.jpg) | ![](after/desktop-demos.jpg) |

At 390 px:

| | Before | After |
|---|---|---|
| Files | ![](before/mobile-files.jpg) | ![](after/mobile-files.jpg) |
| Models and providers | ![](before/mobile-providers.jpg) | ![](after/mobile-providers.jpg) |
| Usage | ![](before/mobile-usage.jpg) | ![](after/mobile-usage.jpg) |
| Run debugger | ![](before/mobile-run-document-node.jpg) | ![](after/mobile-run-document-node.jpg) |

The 1280 px set and the remaining pages are in the two folders under the same
names. Four captures exist only in `after/` because the vision model was not
run for the baseline: `desktop-builder-vision`, `desktop-builder-cross-modal`
(also at 1280 px), `desktop-run-vision` and `desktop-run-cross-modal`.

| Cross-modal workflow | A run on the local vision model |
|---|---|
| ![](after/desktop-builder-cross-modal.jpg) | ![](after/desktop-run-vision.jpg) |

## What the interface does not claim

- Speech is transcription only. No tone, emotion, speaker or sound analysis.
- Embeddings are text only. There is no cross-modal embedding.
- The OpenAI, Anthropic and Gemini adapters are labelled emulator-tested. Only
  an OpenAI-compatible local endpoint is labelled verified live.
- A provider key pays for model calls on that provider. It does not make runs,
  pages, audio seconds or uploads unlimited, and it is never used unless the
  step names it or the key is authorized for automatic routing.
- There are no plans, prices or payment screens.
- Landing illustrations are labelled as illustrations. Figures on the landing
  page are measured results with their conditions, on synthetic data.
- Demo recordings are dated and say what produced them. No speech sample is
  shipped; see [`docs/release/asset-inventory.md`](../../release/asset-inventory.md).

## Motion

Live-run motion on media steps is driven by trace events, like the rest of the
canvas ([`../motion.md`](../motion.md)). Everything is CSS keyframes or SVG; no
animation dependency was added. With `prefers-reduced-motion` the scan line,
level bars, upload bar and landing illustrations stop.
