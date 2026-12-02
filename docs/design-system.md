# Design system

Stagehand is an AI runtime and infrastructure product, and the interface
should read that way:
- near-black and graphite surfaces;
- hairline borders;
- restrained violet, indigo and cyan accents;
- dense but calm typography.

The kit lives in `apps/web/src`. There is a living reference at
**`/design-system`** in the app: every token, component and state on one
page.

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
| Surfaces | `background` #09090b · `surface-sunken` · `surface` (cards) · `surface-raised` (hover, raised controls) · `surface-overlay` (menus, dialogs, tooltips) |
| Text | `foreground` · `muted-foreground` · `subtle` |
| Lines | `border` · `border-strong` · `input` · `ring` |
| Accents | `violet` #8b5cf6 · `indigo` #6366f1 · `cyan` · `primary` (button fill) · `accent-foreground` (violet text) |
| Status | `success` · `warning` · `destructive` · `info` |
| Radius | xs 4 · sm 6 · md 8 · lg 10 · xl 14 · 2xl 18 px |
| Elevation | `shadow-e1` (cards) · `e2` (raised, popovers) · `e3` (dialogs): a 1px top highlight plus a soft dark drop |
| Motion | `duration-fast` 120 · `base` 200 · `slow` 320 · `slower` 560 ms; `ease-out` `cubic-bezier(.16,1,.3,1)` |
| Type | Inter Variable (UI), JetBrains Mono Variable (ids, numbers, code); sizes `2xs` 11 → `6xl` 64 px, negative tracking on large sizes |

### Contrast

These WCAG 2.x ratios were computed from the token values with the WCAG
relative-luminance formula, the same check for every pair.

| Text token | on background | worst surface (overlay) |
|---|---|---|
| foreground | 18.2 | 15.8 |
| muted-foreground | 8.0 | 7.0 |
| subtle | 5.6 | 4.9 |
| accent-foreground (violet text) | 11.2 | 9.7 |
| success / warning / destructive / info | 8.9 / 10.3 / 5.4 / 9.0 | ≥ 4.7 |
| white on `primary` button | 5.4 | — |

`violet` itself is 4.0:1 on the overlay surface. Use it for strokes, icons and
large text; use `accent-foreground` for violet body text.

## Components (`src/components/ui`)

| Component | Notes |
|---|---|
| `Button` | Variants: `default`/`primary`, `secondary`, `outline`, `ghost`, `danger`, `link`. Sizes: `xs`–`lg`, `icon`. `loading` keeps the width and sets `aria-busy` |
| `Input`, `Textarea`, `Select`, `Field` | Sunken fields with a violet focus ring. `Field` wires label, hint and error ids; `aria-invalid` styles the error state |
| `Card` (+ Header/Title/Description/Content/Footer) | Variants: `default`, `raised`, `accent` (gradient border), `ghost` (dashed) |
| `Badge`, `StatusPill`, `StatusDot` | `StatusPill` maps every runtime state: waiting, queued, running, retrying, completed, recovered, failed, dead-lettered, skipped, cancelled, needs reconciliation, budget exceeded. `toExecState()` converts backend strings |
| `Dialog` | `aria-modal`, labelled; focus trapped, Escape and backdrop close, focus returns to the opener |
| `Menu` | Menu button: arrows, Home/End, Escape returns focus, Tab closes |
| `Tooltip` | Hover and focus; `aria-describedby`; Escape hides |
| `Tabs` | Roving tabindex, arrow keys, animated underline |
| `Table` (`TH`, `TR`, `TD`, …) | Uppercase micro-headers, hover rows, horizontal scroll on small screens |
| `Kbd`, `Spinner`, `Skeleton`, `LoadingBlock`, `EmptyState`, `ErrorState`, `Stat` | Loading, empty and error patterns, each with an accessible role |
| `CommandPalette` (layout) | ⌘K / Ctrl+K: a combobox over every page |

## Charts (`src/components/ui/charts.tsx`)

`LineChart` (crosshair tooltip), `ColumnChart`, `BarList`, `StackedBar` and
`Sparkline` are hand-written SVG. They follow these specs:

- **Series colours** in fixed order: `#8b5cf6`, `#0ea5c6`, `#ea6c1e`,
  `#ec4899`, `#3b82f6`. They were validated against the dark surface
  `#101012` with the dataviz palette validator:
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
