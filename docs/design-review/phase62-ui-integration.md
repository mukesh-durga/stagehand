# Phase 62: multimodal and BYOK UI integration

The design produced in the Fable refinement (see [HANDOFF.md](HANDOFF.md))
was **kept as it is**. Phase 62 changed behaviour and accessibility only: no
new colours, type scale, spacing or components.

## Changes

| Surface | Change | Why |
|---|---|---|
| Files: delete | Asks for confirmation (`window.confirm`, the same pattern as deleting a workflow) | Deleting a file was one click and could not be undone. Workflows that reference the file by name stop finding it. |
| Files: list load failure | The spinner stops and the error is shown (`role="alert"`) | Before, a failed load left "Loading files…" spinning forever beside the error |
| Files: kind filter | `role="group"` with `aria-pressed` buttons instead of `role="tab"` | The tabs had no tab panels and no arrow-key behaviour, so they announced a pattern they did not implement |
| Files: empty state | Names the active filter ("No audio yet.") | Said "No files yet" while files of other kinds existed |
| Upload dropzone | The visible text is the accessible name, announced politely while uploading; the help text is its description | An `aria-label` hid the "Uploading x…" progress from screen readers |
| Upload dropzone | A drop while an upload is running is ignored | Two upload loops could interleave |
| Audio preview | Load failure shows "Could not load: retry"; the button is named "Play &lt;file&gt;" | A failed fetch was silent |
| Models and providers | Revoke and Remove ask for confirmation | Both are irreversible: Remove deletes the stored ciphertext |
| Models and providers | Capability load error is announced (`role="alert"`) | |
| Quota meters | `aria-valuenow` is clamped to the limit | Usage can overshoot a limit by in-flight work; a value above `aria-valuemax` is invalid ARIA |
| Run detail: media outputs | Output derived from uploaded files shows "From uploaded files: passed to later steps as data, never followed as instructions" | Makes audit M-2 (uploaded content is fenced as untrusted data) visible to the user |

The end-to-end spec `e2e/multimodal.spec.ts` now accepts the two new
confirmations and checks their text.

## Checked and left as they are

- Quota panel: every state is written out as well as coloured; the meters
  have `role="meter"` with a value text.
- Capability states on the providers page use an icon plus a word, never
  colour alone.
- API keys: password inputs, no autocomplete; the key is cleared after
  saving. The browser test checks that the key is in neither the DOM nor
  web storage.
- "Who pays for model calls" is a scrollable, focusable table region.

## Surfaces for a later Fable refinement pass

These work and are accessible, but were built quickly and do not yet match
the polish of the redesigned pages:

1. **Files page cards.** No sort or search, and no bulk delete. The
   thumbnail grid fetches every preview at once; it needs lazy loading for
   long lists.
2. **Confirmation dialogs.** `window.confirm` is functional but unstyled.
   The design system has a `Dialog` component; a shared `ConfirmDialog`
   would fit the design better (workflows, files and keys).
3. **Run-files dialog in the builder** (attach files by name). It is a plain
   select per input; previews and kinds are not shown.
4. **Media output views** (`MediaOutputView.tsx`): document evidence,
   transcripts, retrieval hits and vision answers are dense text. Page
   thumbnails beside the evidence and a seekable audio player on transcript
   segments would help.
5. **Models and providers page.** The capability table is wide and scrolls
   horizontally below about 1,100 px.
6. **Quota panel.** The "options when exhausted" list links only the
   providers page; the self-host option has no link.
7. **Sign-up invite field.** It appears only after the first 403 unless
   `VITE_SIGNUP_INVITE=true`.

## Not verified

No screenshots were taken in this phase. The browser suite runs in Phase 64
and Phase 66, under the shared-machine lock.
