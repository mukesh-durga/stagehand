# Motion system

No animation library is used. Motion is CSS keyframes and transitions
(`apps/web/tailwind.config.js`, `apps/web/src/index.css`) plus SVG
`animateMotion` for packets travelling along a path. Nothing runs JavaScript
per frame.

## The rule

In the builder, the run debugger and the dashboard, every animation is caused
by a trace event from a real run. Nothing moves to look busy. The only
illustration is the landing-page hero, which is labelled as one in its title
bar and in the caption under it.

## Real execution views

| What you see | What causes it | Where |
|---|---|---|
| Packets travel along an edge | The edge's target node is in the `running` phase (`node_started` seen, no end event yet) | `builder/FlowEdge.tsx`, `builder/liveRun.ts` `decorateEdges` |
| A node gains a ring in its kind colour and a sweeping line along its base | That node is `running` | `builder/CustomNode.tsx` |
| The node header's status changes, and a check pops in | `node_completed` | `CustomNode.tsx` (`animate-pop-in`) |
| Latency replaces the index number in the node header | `node_completed` carries `latency_ms` | `CustomNode.tsx` |
| A chip with the chosen model fades in | `routing_decision` for that node | `CustomNode.tsx`, `lib/runTrace.ts` |
| An amber fallback chip fades in | `fallback_used` | same |
| A retry counter appears; its icon turns while retrying | `retry_scheduled` | same |
| The wrench icon turns | a tool call is open (`tool_called` without its completion) | same |
| The branch a router took turns green; the others dim and dash | `branch_selected` on the router, `node_skipped` on targets | `liveRun.ts` `edgeClass`, edge styles in `index.css` |
| Skipped nodes dim; reused nodes get a cyan outline | `node_skipped`, `checkpoint_reused` | `CustomNode.tsx` |
| A scan line crosses a vision or document step's icon; a transcribe step's icon shows moving level bars | that media step is `running` (same condition as the ring) | `CustomNode.tsx` `IconChip`; keyframes `scan` and `eq` in `tailwind.config.js` |
| A media node lists the files it read, then a one-line result ("2 pages, OCR", "19 s transcribed") | `artifact_loaded`, then `document_processed` / `transcription_completed` / `retrieval_completed` | `CustomNode.tsx`, `lib/runTrace.ts` (`MediaActivity`, `mediaNote`) |
| A "your key" marker appears on a step | `resource_switched` to a user credential, or a `model_called` whose resource is the user's key | same |
| Parallel branches animate at the same time | several nodes are `running` at once; each edge and node is driven independently | same |
| Rows slide into the live trace panel | a new event arrived over the WebSocket | `builder/LiveTracePanel.tsx` |
| Waterfall bars pulse | the node or call is still open | `runs/NodeLanes.tsx` |
| The dashboard step list fills in and its bar advances | steps of the latest run, from its trace | `dashboard/DashboardPage.tsx` `RunSpotlight` |

Updates are batched: however many events arrive in a frame, the canvas gets
one update, and only nodes whose state changed are replaced
(`applyNodeStates`).

## Interface motion

| Element | Motion |
|---|---|
| Inspector, node detail, event detail | slide in from the right, keyed by the selected item |
| Dialogs, command palette, menus, context menu | scale and fade in from their origin; backdrop fades |
| Tooltips | fade in |
| Bar lists and comparison bars | grow from the left once; later changes transition their width |
| Line charts | draw in once (`pathLength` normalised, so duration does not depend on length) |
| Rings | segments are drawn with stroke dashes; no continuous animation |
| Skeletons | a shimmer while data loads |
| Upload queue | an indeterminate bar on each file while it uploads (`indeterminate` keyframes); the row settles to "stored" and clears after a moment |
| Transcript | the segment under the audio playhead is highlighted as playback moves; nothing moves when audio is not playing |
| Buttons, rows, cards | 120 ms colour transitions; landing cards light their border under the pointer |
| Landing sections | fade and rise once when they first enter the viewport |

## The landing hero (illustration)

`features/public/HeroRuntime.tsx` steps through eight stages: a request
arrives, it is queued, the policy picks a model, branches run in parallel, a
tool is called, a checkpoint is written, the worker dies, another worker
resumes from the checkpoint. Each stage lists the trace events the engine
emits at that point. The stages can be paused and stepped by hand. Three
packets per live edge use `animateMotion` with negative `begin` offsets so
they are evenly spaced from the first frame.

Since the multimodal refinement the hero also shows four input chips (text,
image, PDF, audio) feeding the request, one branch is a document step, and
`FILE` events appear in the stage captions. The `#multimodal` section adds
five small SVG illustrations (`landing/visuals.tsx`: `ModalityFlow`,
`CapabilityRouting`, `OwnKeyLanes`, `QuotaLedger`, `MediaResults`). They are
illustrations of real mechanisms, labelled as such, with no measured figures
in them. All of it is CSS keyframes and SVG `animateMotion`: no animation
library was added, and `prefers-reduced-motion` stops every one of them.

## Cost controls

- **Reduced motion.** Under `prefers-reduced-motion: reduce`, animation and
  transition durations collapse to 1 ms, packets are not rendered, scroll
  reveals show their content immediately and the hero shows its final stage.
  A browser test asserts that no animation is running in that mode.
- **Off screen.** The hero stops advancing and its looping animations are
  paused when it leaves the viewport (`useOnScreen`, `data-offscreen`); the
  stream-lane illustration and the architecture sweep do the same.
- **Hidden tab.** The hero does not advance while the document is hidden.
- **Compositor only.** Looping animations change `opacity` and `transform`;
  none animates layout properties.
- **Large traces.** The trace list is paged (200 rows), the waterfall draws at
  most 400 lanes, and call rows are off by default above 4,000 events.

Measured frame times are in [validation.md](validation.md).
