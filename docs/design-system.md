# Design system

Stagehand is an AI runtime and infrastructure product, and the interface
should read that way:
- ink-blue surfaces (hue 228), not neutral grey;
- blue-tinted hairline borders;
- one controlled violet, blue and cyan light per page;
- one colour per node kind, kept apart from the colours that mean run state;
- dense but calm typography.

The direction ("Deep Field") and the references it was drawn from are in
`docs/design-review/reference-analysis.md`. The kit lives in `apps/web/src`.
There is a living reference at **`/design-system`** in the app: every token,
component and state on one page.

## Principles

1. **The data is loud, the chrome is quiet.** Accents mark state, focus and
   data, never decoration for its own sake. Use one gradient-bordered element
   per view at most.
2. **One state vocabulary everywhere.** The canvas, timelines, tables and the
   landing page use the same colours and labels for the same execution states.
3. **Motion explains.** Animation shows something the system is doing:
   - data moving along an edge;
   - a node starting;
   - an event arriving;
   - a worker being replaced.

   Nothing loops just to look busy. Under `prefers-reduced-motion`,
   transitions resolve instantly and pulses stop.
4. **Accessible by construction.**
   - AA contrast on every surface (computed, below);
   - visible keyboard focus;
   - WAI-ARIA patterns for dialogs, menus, tabs and comboboxes;
   - charts carry a hidden data table.
5. **No third-party runtime assets.** Fonts are self-hosted (OFL) and charts
   are hand-written SVG, so the strict CSP (`script-src 'self'`, no
   `unsafe-inline`) holds.

## Tokens

These are defined as HSL triplets in `src/index.css` and mapped to Tailwind
names in `tailwind.config.js`.

| Group | Tokens |
|---|---|
| Surfaces | `background` #08090f · `surface-sunken` · `surface` #0e1018 (panels) · `surface-raised` #141721 (hover, raised controls) · `surface-overlay` #1b1d29 (menus, dialogs, tooltips) |
| Text | `foreground` · `muted-foreground` · `subtle` |
| Lines | `border` · `border-strong` · `input` · `ring` |
| Accents | `violet` #895af6 · `indigo` · `blue` · `cyan` · `primary` (button fill) · `accent-foreground` (violet text) |
| Node kinds | `node-input` #21d5ed · `node-agent` #9d76f9 · `node-tool` #f99543 · `node-router` #f4679b · `node-output` #6c99f9 |
| Status | `success` · `warning` · `destructive` · `info` |
| Radius | xs 4 · sm 6 · md 8 · lg 10 · xl 14 · 2xl 18 px |
| Elevation | `shadow-panel` (flat panels: a 1px top highlight) · `shadow-e1` · `e2` (raised, popovers) · `e3` (dialogs, the landing preview) |
| Motion | `duration-fast` 120 · `base` 200 · `slow` 320 · `slower` 560 ms; `ease-out` `cubic-bezier(.16,1,.3,1)` |
| Type | Inter Variable (UI), JetBrains Mono Variable (ids, numbers, code, index labels); sizes `2xs` 11 → `6xl` 64 px, negative tracking on large sizes |

### Node kinds and run state

Colour has two jobs and they never overlap.

- **Kind** says what a step is. A `.kind-input`, `.kind-agent`, `.kind-tool`,
  `.kind-router` or `.kind-output` class sets `--kind`, and children use
  `text-kind`, `bg-kind/15`, `border-kind/40`. The builder palette, node
  headers, edges, the minimap, waterfall tags, event tags and the landing
  illustration all use it.
- **State** says what happened to it: success green, failure red, warning
  amber, reused cyan outline, skipped dashed and dimmed. `StatusGlyph` gives
  each state its own shape as well, so state never depends on colour alone.

Media steps (vision, document, transcribe, retrieve) share one kind colour
(`--node-media`); the icon tells them apart.

### Data kinds (modality)

What moves through a workflow has a third vocabulary, and it has **no colour
of its own**: an icon and a word, from `features/media/modality.tsx`.

| Kind | Used for |
|---|---|
| `text`, `image`, `pdf`, `audio` | what a file is and what a step accepts |
| `transcript`, `fields`, `passages`, `json`, `vectors` | what a media step produces |

- `KindGlyph` is the icon; `KindChip` is icon and word (`tone="kind"` takes
  the surrounding node's colour, `"muted"` is neutral).
- `FlowRail` is "image · PDF → JSON": what a step reads and what it hands on.
  It is on palette rows and media node cards, and it carries the sentence as
  its accessible name.
- The same chips appear on the Files page, the run-files dialog, the upload
  drop zone, edges that leave a media step (`edge-carries`), the run debugger
  and the landing page, so a file can be followed from upload to answer.

Provenance on the Demos page works the same way (`features/demos/parts.tsx`
`ProvenanceTag`): **Live**, **Recording**, **Synthetic data** and
**Emulator-tested** are an icon and a word in neutral ink, never a colour.

### Contrast

These WCAG 2.x ratios were computed from the token values with the WCAG
relative-luminance formula, the same check for every pair.

| Text token | on background | on surface | worst surface (overlay) |
|---|---|---|---|
| foreground | 18.0 | 17.3 | 15.2 |
| muted-foreground | 8.9 | 8.5 | 7.5 |
| subtle | 5.9 | 5.6 | 5.0 |
| accent-foreground (violet text) | 11.2 | 10.7 | 9.4 |
| success / warning / destructive / info | 8.9 / 11.7 / 5.4 / 9.0 | 8.6 / 11.2 / 5.2 / 8.6 | 7.5 / 9.9 / 4.6 / 7.6 |
| node input / agent / tool / router / output | 11.2 / 6.0 / 8.9 / 6.9 / 7.1 | 10.7 / 5.8 / 8.5 / 6.6 / 6.8 | 9.4 / 5.1 / 7.5 / 5.8 / 6.0 |
| white on `primary` button | 5.4 | — | — |

Tags put a kind or status colour on a tint of itself. The lowest of those
pairs are agent violet on its 15% tint (4.8) and destructive on its 12% tint
(4.6); both pass AA for normal text.

`violet` itself is 3.9:1 on the overlay surface. Use it for strokes, icons and
large text; use `accent-foreground` for violet body text.

## Components (`src/components/ui`)

| Component | Notes |
|---|---|
| `Button` | Variants: `default`/`primary`, `secondary`, `outline`, `ghost`, `danger`, `link`. Sizes: `xs`–`lg`, `icon`. `loading` keeps the width and sets `aria-busy` |
| `Input`, `Textarea`, `Select`, `Field` | Sunken fields with a violet focus ring. `Field` wires label, hint and error ids; `aria-invalid` styles the error state |
| `Card` (+ Header/Title/Description/Content/Footer) | Variants: `default`, `raised`, `accent` (gradient border), `ghost` (dashed) |
| `Badge`, `StatusPill`, `StatusDot`, `StatusGlyph` | `StatusPill` maps every runtime state: waiting, queued, running, retrying, completed, recovered, failed, dead-lettered, skipped, cancelled, needs reconciliation, budget exceeded. `toExecState()` converts backend strings |
| `Dialog` | `aria-modal`, labelled; focus trapped, Escape and backdrop close, focus returns to the opener |
| `ConfirmDialog` | Confirmation for something that cannot be undone (delete a file, revoke a key). Built on `Dialog`; names the item in its title, starts focus on Cancel, and shows progress on the confirm button. Use it instead of `window.confirm` |
| `Menu` | Menu button: arrows, Home/End, Escape returns focus, Tab closes |
| `Tooltip` | Hover and focus; `aria-describedby`; Escape hides |
| `Tabs` | Roving tabindex, arrow keys, animated underline |
| `Table` (`TH`, `TR`, `TD`, …) | Uppercase micro-headers, hover rows, horizontal scroll on small screens |
| `Kbd`, `Spinner`, `Skeleton`, `LoadingBlock`, `EmptyState`, `ErrorState`, `Stat` | Loading, empty and error patterns, each with an accessible role |
| `JsonView` | Syntax-coloured JSON with a copy button; scrolls inside its box and takes keyboard focus |
| `PageHeader` | The page header pattern: an index label ("Observe / Runs"), title, description, actions |
| CSS classes (`index.css`) | `.panel` (flat surface), `.panel-glass` (floating), `.index-label` (mono section label), `.segmented` (view switch), `.aurora` and `.prism` (the one light per page), `[data-reveal]` (scroll reveal) |
| `CommandPalette` (layout) | ⌘K / Ctrl+K: a combobox over every page |

## Charts (`src/components/ui/charts.tsx`)

`LineChart` (crosshair tooltip), `ColumnChart`, `BarList`, `StackedBar`,
`Ring`, `ScatterChart` (groups differ by colour and marker shape) and
`Sparkline` are hand-written SVG. They follow these specs:

- **Series colours** in fixed order: `#8b5cf6`, `#0ea5c6`, `#ea6c1e`,
  `#ec4899`, `#3b82f6`. They were re-validated on 2026-12-02 against the panel surface
  `#0e1018` with the dataviz palette validator:
  - lightness band 0.48–0.70: pass;
  - chroma ≥ 0.1: pass;
  - worst adjacent CVD ΔE 14.2: pass;
  - normal-vision ΔE ≥ 17.5: pass;
  - ≥ 3:1 contrast: pass.

  A 6th series folds into "Other"; colours are never cycled.
- **Marks:** 2px lines, an area wash at 10%, bars at most 24px thick with
  4px rounded data-ends, and 2px surface gaps in stacks.
- **Axes:** one y-axis, never two; hairline gridlines.
- **Text** uses text tokens, never series colours.
- **Legend** for ≥ 2 series; none for one.
- **Tooltip** on hover; every chart also renders a visually hidden `<table>`
  with its numbers.
- **Data honesty.** A chart that shows sample or demonstration data must say
  so in its caption (see the dashboard and demo pages).

## Layout

- **App shell:**
  - a 240px sidebar grouped into Build, Observe and Operate; admin-only items
    are hidden for other users;
  - a header with breadcrumbs and live API/DB health;
  - a skip link;
  - on mobile the sidebar becomes a drawer.
- **Page width:** content pages use `max-w-6xl`; the builder and the run
  debugger are full-bleed.
- **Spacing:** a 4px base; page padding 16 / 24 / 32px by breakpoint.
