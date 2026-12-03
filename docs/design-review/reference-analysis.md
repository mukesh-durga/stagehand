# Reference analysis and design direction

Seven images were supplied in `docs/design-references/` (kept unmodified on the
development branch; they are other parties' work and are not part of the public
release, so this page describes them in words only).
Each was inspected individually. This file records what each one shows, which
principles were adopted, where they landed in the code, and what was
deliberately left out.

Stagehand is an AI agent orchestration runtime. Two of the references (26, 27)
depict a theatrical production tool that shares the name. Their layout ideas
were used; their subject matter (stages, lighting, crew, scenes) was not.

## Per reference

### 21.jpeg: Vercel home page

What it shows: a black page framed by a thin square grid with crosshair marks
at the frame corners; one large prismatic light rising from the bottom centre;
a single-line headline; two pill buttons (white primary, dark secondary).

| Principle adopted | Where |
|---|---|
| A framed grid with crosshairs behind the hero | `LandingPage.tsx` hero (`.bg-grid-lg`, `Crosshair`) |
| One light source per page, not a glow on every element | `.prism` on the landing hero and the sign-in aside; `.aurora` in the app shell |
| White pill primary action, dark pill secondary | `landing/pill.ts`, hero and footer calls to action |
| Short headline, one supporting sentence | hero copy |

Not adopted: the full rainbow spectrum. Stagehand's light is limited to
violet, blue and cyan so that orange, rose, green and red stay free to mean
node kind and run state.

### 22.jpeg: Linear issue list

What it shows: a quiet sidebar with a "New issue" button and a search button
side by side, plain-text navigation, sentence-case group labels; a list of
dense rows grouped under tinted headers, each row led by a status glyph whose
shape encodes the state.

| Principle adopted | Where |
|---|---|
| Primary action plus search at the top of the sidebar | `Sidebar.tsx` ("New workflow", "Jump to a page") |
| Sentence-case group labels, low-contrast inactive items | `Sidebar.tsx` |
| Status as a glyph with a distinct shape per state | `StatusGlyph` in `components/ui/status.tsx`, used in the runs list and the dashboard |
| Dense rows separated by hairlines, not cards | runs list, recent runs, trace rows (`EventLine.tsx`) |

### 23.jpeg: "Foundry" agent canvas concept

What it shows: a node canvas where every node has a coloured header strip
naming its kind and an index number; one colour per kind (trigger teal, model
violet, tool amber, action orange) reused in the palette and the inspector; an
inspector whose header takes the selected node's colour; branch outputs
labelled on the node; mono uppercase section labels.

| Principle adopted | Where |
|---|---|
| Typed node header with kind and index | `CustomNode.tsx` |
| One colour per node kind, used everywhere that kind appears | `--node-*` tokens and `.kind-*` classes in `index.css`; builder palette, minimap, edges, waterfall tags, landing illustration |
| Inspector header tinted by the selected node | `NodeConfigPanel.tsx` |
| Branch labels on router outputs and on edges | `CustomNode.tsx`, `FlowEdge.tsx` |
| Mono uppercase index labels ("01 / Durable execution") | `.index-label` |

Not adopted: the teal-tinted background and the heavy coloured node borders.
Stagehand nodes keep a neutral body and put colour in the header strip and
icon only, so run state (running, failed, reused) can use the border.

### 24.jpeg: trace timeline (waterfall)

What it shows: one shared time axis; a row per span with a coloured kind badge
(TRACE, GENERATION, SPAN) and a bar positioned on the axis; bar colour matches
the badge; children indented under their parent.

| Principle adopted | Where |
|---|---|
| Waterfall on one time axis, a row per step | `NodeLanes.tsx` |
| Kind badge in front of every row, bar in the same colour | `NodeLanes.tsx` (INPUT, AGENT, TOOL, ROUTER, OUTPUT, MODEL) |
| Child rows for model and tool calls under their node | `lib/spans.ts` pairs call and completion events; `NodeLanes.tsx` draws them |
| Tagged event rows in the event list | `eventStyle.ts`, `EventLine.tsx` |

### 25.png: "Stagehand" command-center concept

What it shows: a dashboard built as a command center: a band of four numbers
with sparklines, the current workflow drawn as a small graph beside a
"Live Run" step list, recent executions, a model-routing ring, and a system
health panel.

| Principle adopted | Where |
|---|---|
| One band of headline numbers | `DashboardPage.tsx` KPI band |
| The latest run drawn as its graph, with its steps beside it | `RunSpotlight` in `DashboardPage.tsx` (real run, real trace) |
| A ring for outcome share | `Ring` in `components/ui/charts.tsx` |
| System health as a compact list | `HealthPanel` |

Not adopted: the "AI-Powered Stage Setup" prompt box and "Generate Stage"
button (Stagehand has no such feature), the marketing tiles inside the app,
and every number in the image. The dashboard shows only values returned by
the API; the routing panel lists only models that were actually chosen.

### 26.png: stage animation editor (theatrical)

What it shows: a 3D stage scene with a track timeline below it and an
assistant panel on the right.

| Principle adopted | Where |
|---|---|
| Segmented tabs for switching views of one object | `.segmented` (trace filters, timeline detail, dashboard window, landing preview tabs) |
| Parallel tracks on a shared time axis | the same waterfall as reference 24 |

Not adopted: the stage, actors, lighting and rigging imagery, the credits
meter, and the suggestion cards with confidence percentages.

### 27.png: stage control center (theatrical)

What it shows: a control dashboard with a lime accent, a stepper for the
current scene, a health ring and an activity feed.

| Principle adopted | Where |
|---|---|
| A stepper for the current run | the step list in `RunSpotlight` |
| An activity feed with timestamps | "Recent activity" on the dashboard |

Not adopted: the lime accent (it would collide with the success colour), the
stage imagery, and crew and equipment concepts.

## Final design direction: "Deep Field"

1. **Surfaces.** Ink blue, not neutral grey: background `228 32% 4.6%`,
   surface `228 26% 7.4%`, raised `228 23% 10.4%`. Borders are blue-tinted
   hairlines. Panels are flat with a 1 px top highlight; shadows are reserved
   for things that float (palette, dialogs, the landing preview).
2. **One light per page.** A single violet to blue to cyan light (`.prism` on
   public pages, a much dimmer `.aurora` in the app). No gradient borders or
   glows on ordinary components.
3. **Colour has two jobs and they do not overlap.** Node kind: input cyan,
   agent violet, tool orange, router rose, output blue. Run state: success
   green, failure red, warning amber, reused cyan outline, skipped dashed.
   Kind colours never signal state, and state colours never signal kind.
4. **Type.** Inter for interface text, JetBrains Mono for identifiers,
   measurements and index labels. Headings are tight (-0.035 em to -0.045 em).
5. **Density.** Rows and hairlines over nested cards. Card grids are used only
   where each card carries a picture of something real (workflow thumbnails).
6. **Motion comes from state.** In the builder and the debugger, every
   animation is caused by a trace event: packets travel an edge only while its
   target node is running, a check appears when `node_completed` arrives, the
   routed-model chip appears on `routing_decision`. Only the landing-page hero
   is an illustration, and it is labelled as one.
7. **Honesty.** No customer logos, testimonials or usage figures. Every number
   on the landing page is a recorded measurement with its conditions and
   source file. The routing pages state that the online learner scored below
   always-strong.
