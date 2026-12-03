# Asset inventory for the public release (Phase 78)

Every tracked image, recording, audio file and PDF in the repository, grouped
by where it came from and whether it can be published. Counted from
`git ls-files` on 2026-12-03 at `enhancement-iii`: 277 files, 45.7 MB.

**Status on the release branch (Phases 80–81).** `release/multimodal-runtime`
was rebuilt from the public `main` without the files in groups 3–5 anywhere in
its history, verified by object (none of their 15 blobs is reachable). Group 5
was replaced by redistributable speech at the same paths
([speech-fixtures.md](speech-fixtures.md)). The originals remain only on the
local development branch `enhancement-iii` and tag
`backup/enhancement-iii-2026-12-03`; nothing was deleted from there and
nothing was pushed. The tables below are the Phase 78 inventory of the
development branch.

## Summary

| Group | Files | Size | Publish? |
|---|---|---|---|
| 1. Stagehand-owned screenshots and recordings | 232 | 37.8 MB | Yes |
| 2. Original illustrations | 1 file, the rest is code | <0.1 MB | Yes |
| 3. Third-party design references | 4 | part of 5.9 MB | **No** |
| 4. Concept mockups with invented figures | 3 | part of 5.9 MB | **No** |
| 5. Generated speech samples (macOS voices) | 8 | 1.6 MB | **No**; replaced on the release branch |
| 6. Generated test documents and images | 29 | 0.7 MB | Yes, with one note |
| 7. Fonts and icons (npm packages, not tracked files) | — | — | Yes |

## 1. Stagehand-owned screenshots and recordings (publish)

Captures of this application, made by its own scripts and browser tests
against local data. Accounts in them are generated test accounts at
`example.com`; inputs are synthetic.

| Path | Files | What |
|---|---|---|
| `apps/web/public/previews/` | 4 jpg | Product screenshots shown on the landing page (builder, dashboard, debugger, document evidence) |
| `docs/release/screenshots/` | 35 jpg | Release screenshots written by the browser suite (`SCREENSHOTS=1`) |
| `docs/release/screenshots-final/` | 14 png | Final acceptance screenshots |
| `docs/release/recordings/` | 3 webm | Screen recordings: landing animation, a live real-model run, the recovery demonstration. Video only, no audio track |
| `docs/design-review/before/`, `after/` | 96 jpg | Before and after captures of the redesign |
| `docs/design-review/multimodal-refinement/before/`, `after/` | 71 jpg | Before and after captures of this refinement |
| `docs/design-review/multimodal-refinement/recordings/` | 1 webm, 3 jpg | One real run of the document workflow on a generated invoice. Video only, no audio track |
| `docs/design-review/recordings/` | 2 webm, 3 jpg | Hero and workflow-execution recordings |

Check before publishing: the screenshots show model names, synthetic ticket
text and test e-mail addresses only. They were not individually re-reviewed
for this inventory; they come from scripts that sign up throwaway accounts.

## 2. Original illustrations (publish)

- `apps/web/public/favicon.svg`: the Stagehand mark, drawn for this project.
- Landing-page illustrations are inline SVG written in the codebase
  (`features/public/HeroRuntime.tsx`, `features/public/landing/visuals.tsx`).
  They are labelled as illustrations on the page and contain no third-party
  artwork, logos or measured figures.
- Provider tiles on Models and providers use text monograms, not provider
  logos.

## 3. Third-party design references (exclude)

Supplied as inspiration for the redesign. They are other companies' or
designers' work and must not ship in the public repository or in any page of
the application. No application page references them (checked: nothing under
`apps/web/src` or `apps/web/public` points at `docs/design-references/`).

| File | What it shows |
|---|---|
| `docs/design-references/21.jpeg` | Vercel's home page (logo, trademark, marketing copy) |
| `docs/design-references/22.jpeg` | Linear's app, with a person's avatar |
| `docs/design-references/23.jpeg` | "Foundry" agent-builder concept, credited to another designer |
| `docs/design-references/24.jpeg` | A third-party LLM-tracing product's trace view |

## 4. Concept mockups with invented figures (exclude)

| File | What it shows | Why exclude |
|---|---|---|
| `docs/design-references/25.png` | A "Stagehand" dashboard concept with made-up numbers (1,248 executions, 98.7% success, $4.21, "20.5% lower latency at 96.3% quality") | Origin and licence unknown, and the figures are not measurements; a reader could take them for results |
| `docs/design-references/26.png`, `27.png` | "Stagehand" theatre-production concepts | Origin unknown; they describe a different product |

## 5. Generated speech samples (not published; replaced)

> Replaced on the release branch by nine Piper clips (eight paths plus the
> probe clip) from a public-domain-trained voice; see
> [speech-fixtures.md](speech-fixtures.md). The text below describes the
> development-branch originals.

Synthesised with the macOS `say` command and Apple system voices (Samantha,
Daniel, Karen, Moira, Rishi) from text written for this project. Apple's
terms for redistributing that output have not been reviewed, so these are
for internal verification only.

| Path | Files | Used by |
|---|---|---|
| `apps/worker/demos/media/call_urgent.wav`, `call_routine.wav` | 2 | Multimodal reference workflows; `e2e/multimodal.spec.ts` and `e2e/real-multimodal.spec.ts` upload them |
| `apps/worker/evals/multimodal/data/asr_0.wav` … `asr_4.wav` | 5 | Speech evaluation set (the WER figure) |
| `apps/worker/tests/data/support_call.wav` | 1 | Worker transcription tests |

The application does not ship or link to any of them: the Demos page tells
visitors to upload their own recording.

If they are excluded, the tests and evaluations that read them cannot run
from a fresh clone. Two ways to resolve that before release, both for the
owner to choose:

1. Confirm that the voices' licence allows redistribution, then publish as is.
2. Regenerate the eight files with an openly licensed voice (the generators
   are `worker/media/samples.py: speech_wav`, `demos/multimodal_media.py` and
   `evals/multimodal/dataset.py`), then re-run the speech evaluation, because
   the recorded WER belongs to the current audio.

## 6. Generated test documents and images (publish, one note)

Invoices, contracts, runbooks, alert and status screenshots, and the OCR and
vision evaluation images, produced by the project's own generators from
synthetic text.

| Path | Files |
|---|---|
| `apps/worker/demos/media/` | 3 png, 5 pdf |
| `apps/worker/evals/multimodal/data/` | 12 png, 9 pdf |

Note: the generators draw text with a system font when one is present (Arial
or Helvetica on macOS, DejaVu Sans on Linux). The committed files are
rasterised pages, not font files, which font licences normally allow. Image-only
PDFs embed no font. If a stricter position is wanted, regenerate them on
Linux, where the generator uses DejaVu Sans.

## 7. Fonts and icons (publish)

Installed from npm, not committed: Inter and JetBrains Mono through
`@fontsource-variable` (SIL OFL 1.1), icons from `lucide-react` (ISC).

## Assets with uncertain rights, in one place

- `docs/design-references/25.png`, `26.png`, `27.png`: origin unknown.
- The eight original `.wav` files: Apple voice redistribution terms not
  reviewed. Not in the release branch.

## What to exclude from the public release branch

- `docs/design-references/` (all seven files).
- The eight `.wav` files in section 5, until one of the two options there is
  taken.

These files were added in local commits (`42a1268` for the references;
`ec3712a`, `1e03b85` and `21dfba5` for the audio). Deleting them in a new
commit would still publish them in the branch history, so the release branch
was built without them instead: every development commit was replayed onto
`591f9d1` minus these paths ([history-map.tsv](history-map.tsv),
[release-equivalence.md](release-equivalence.md)). The development branch was
not rewritten.

The documents that describe the references in words
(`docs/design-review/reference-analysis.md`, `docs/design-review/README.md`,
`docs/design-review/HANDOFF.md`, `docs/upgrade/HANDOFF-OVERNIGHT.md`) can stay;
any image links in them would need removing with the files.
