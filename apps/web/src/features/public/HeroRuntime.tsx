import { Bot, Check, GitBranch, Layers, LogIn, LogOut, Pause, Play, ScanText, SkipForward, Wrench, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { DATA_KIND, type DataKind } from "@/features/media/modality";
import { useReducedMotion } from "@/hooks/useReducedMotion";
import { useOnScreen } from "@/hooks/useReveal";
import { cn } from "@/lib/utils";

/**
 * Hero illustration: one run through the runtime, step by step.
 *
 * It explains the mechanism, and it is an ILLUSTRATION: the event names and
 * order match what the engine emits for this kind of run, but nothing here
 * is measured and nothing is executed. The request carries a message and
 * three attached files (image, PDF, audio), and one of the two parallel
 * branches is a document step. Packets travel along the edges that
 * carry data in the current step (SVG animateMotion, no JavaScript per
 * frame). Controls: play/pause, step, and jump to a step. It pauses when
 * off-screen or the tab is hidden, and under prefers-reduced-motion it does
 * not auto-play and draws no packets.
 */

type NodeId = "req" | "queue" | "router" | "a" | "b" | "tool" | "out";
type Kind = "input" | "run" | "router" | "agent" | "tool" | "output" | "media";

const W = 108;
const H = 52;
const P: Record<NodeId, [number, number]> = {
  req: [72, 222], queue: [200, 222], router: [330, 222], a: [478, 142], b: [478, 302], tool: [626, 74], out: [686, 222],
};
const NODES: Record<NodeId, { kind: Kind; icon: LucideIcon; title: string; sub: string }> = {
  req: { kind: "input", icon: LogIn, title: "Request", sub: "POST /run" },
  queue: { kind: "run", icon: Layers, title: "Queue", sub: "stream" },
  router: { kind: "router", icon: GitBranch, title: "Router", sub: "UCB policy" },
  a: { kind: "agent", icon: Bot, title: "Agent", sub: "triage" },
  b: { kind: "media", icon: ScanText, title: "Document", sub: "read PDF" },
  tool: { kind: "tool", icon: Wrench, title: "Tool", sub: "search" },
  out: { kind: "output", icon: LogOut, title: "Output", sub: "join" },
};
const EDGES: [NodeId, NodeId][] = [["req", "queue"], ["queue", "router"], ["router", "a"], ["router", "b"], ["a", "tool"], ["a", "out"], ["b", "out"]];

/** What a request can carry: a message and attached files, each named by id. */
const INPUTS: { kind: DataKind; y: number }[] = [
  { kind: "text", y: 150 }, { kind: "image", y: 198 }, { kind: "pdf", y: 246 }, { kind: "audio", y: 294 },
];
const IN_X = -62, IN_W = 50, IN_H = 26;
const inputPath = (y: number) => {
  const x1 = IN_X + IN_W, x2 = P.req[0] - W / 2, y2 = P.req[1];
  const mx = (x1 + x2) / 2;
  return `M${x1},${y} C${mx},${y} ${mx},${y2} ${x2},${y2}`;
};

/** A horizontal cubic from the right edge of `s` to the left edge of `t`. */
function edgePath(s: NodeId, t: NodeId): string {
  const x1 = P[s][0] + W / 2, y1 = P[s][1];
  const x2 = P[t][0] - W / 2, y2 = P[t][1];
  const mx = (x1 + x2) / 2;
  return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
}

type EventKind = "run" | "route" | "node" | "tool" | "ckpt" | "lease" | "recover" | "file";
const EVENT_STYLE: Record<EventKind, { tag: string; cls: string }> = {
  run: { tag: "RUN", cls: "kind-run" },
  route: { tag: "ROUTE", cls: "kind-router" },
  node: { tag: "NODE", cls: "kind-agent" },
  tool: { tag: "TOOL", cls: "kind-tool" },
  ckpt: { tag: "CKPT", cls: "kind-ok" },
  lease: { tag: "LEASE", cls: "kind-bad" },
  recover: { tag: "RECOVER", cls: "kind-recover" },
  file: { tag: "FILE", cls: "kind-media" },
};

interface Stage {
  caption: string;
  detail: string;
  active: NodeId[];
  done: NodeId[];
  packets: [NodeId, NodeId][];
  worker: "a" | "b" | "crash";
  model?: "strong" | "light";
  events: [EventKind, string][];
  reused?: NodeId[];
  checkpoints: number;
}

const STAGES: Stage[] = [
  { caption: "A request arrives with its files", detail: "POST /workflows/{id}/run names the uploaded files by id, commits the run (transactional outbox) and returns 202 at once.",
    active: ["req"], done: [], packets: [["req", "queue"]], worker: "a", checkpoints: 0, events: [["run", "run_created · queued"]] },
  { caption: "Durable queue", detail: "The run waits on a Redis stream lane. A worker claims it with a lease (fencing token 1).",
    active: ["queue"], done: ["req"], packets: [["queue", "router"]], worker: "a", checkpoints: 0, events: [["run", "run_started · worker-a · token 1"]] },
  { caption: "The router picks a model", detail: "UCB scores each model from evaluated history and picks the strong one for this step.",
    active: ["router"], done: ["req", "queue"], packets: [], worker: "a", model: "strong", checkpoints: 0, events: [["route", "routing_decision · strong model"]] },
  { caption: "Branches run in parallel", detail: "An agent triages the message while a document step reads the attached PDF, each with its own budget and quota reservation.",
    active: ["a", "b"], done: ["req", "queue", "router"], packets: [["router", "a"], ["router", "b"]], worker: "a", model: "strong", checkpoints: 0,
    events: [["node", "node_started · triage"], ["node", "node_started · read-pdf"], ["file", "artifact_loaded · runbook.pdf"]] },
  { caption: "A dynamic tool call", detail: "The triage agent chooses an allowlisted tool at run time. The call is traced and receipted.",
    active: ["tool", "b"], done: ["req", "queue", "router"], packets: [["a", "tool"]], worker: "a", model: "strong", checkpoints: 1,
    events: [["tool", "tool_called · search"], ["tool", "tool_completed · 1 receipt"], ["ckpt", "checkpoint · triage"]] },
  { caption: "The worker crashes", detail: "worker-a dies mid-run. Its lease stops renewing, and its unfinished branch is lost with it.",
    active: [], done: ["req", "queue", "router", "a", "tool"], packets: [], worker: "crash", model: "strong", checkpoints: 1,
    events: [["lease", "lease expired · worker-a"]] },
  { caption: "Another worker recovers", detail: "worker-b acquires the run with fencing token 2. The checkpointed branch is reused, not re-executed; stale writes from token 1 are rejected.",
    active: ["b"], done: ["req", "queue", "router", "a", "tool"], packets: [], worker: "b", model: "strong", reused: ["a", "tool"], checkpoints: 1,
    events: [["recover", "run_recovered · worker-b · token 2"], ["ckpt", "checkpoint reused · triage"], ["node", "node_started · read-pdf"]] },
  { caption: "Completed, exactly once per effect", detail: "Both branches join at the output. The tool's receipt prevents a duplicate side effect.",
    active: ["out"], done: ["req", "queue", "router", "a", "b", "tool"], packets: [["a", "out"], ["b", "out"]], worker: "b", model: "strong",
    reused: ["a", "tool"], checkpoints: 2, events: [["file", "document_processed · 3 pages"], ["node", "node_completed · output"], ["run", "run_completed · 2 attempts"]] },
];

const PACKET_DUR = 1.5;

export function HeroRuntime({ className }: { className?: string }) {
  const reduced = useReducedMotion();
  const [step, setStep] = useState(0);
  const [playing, setPlaying] = useState(!reduced);
  const { ref: root, visible } = useOnScreen<HTMLDivElement>(0.2);

  useEffect(() => setPlaying(!reduced), [reduced]);
  useEffect(() => {
    if (!playing || !visible) return;
    const t = window.setInterval(() => {
      if (document.visibilityState === "visible") setStep((s) => (s + 1) % STAGES.length);
    }, step === STAGES.length - 1 ? 3600 : 2400);
    return () => window.clearInterval(t);
  }, [playing, visible, step]);

  const st = STAGES[step];
  const events = STAGES.slice(0, step + 1).flatMap((s, i) => s.events.map(([kind, text]) => ({ kind, text, i })));
  const stateOf = (n: NodeId) => (st.reused?.includes(n) ? "reused" : st.active.includes(n) ? "active" : st.done.includes(n) ? "done" : "idle");
  const flowing = visible && !reduced;

  return (
    <div ref={root} data-offscreen={!visible} className={cn("relative overflow-hidden rounded-2xl border border-white/[0.08] bg-surface-sunken/85 shadow-e3 backdrop-blur-xl", className)}>
      <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-white/25 to-transparent" />
      <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex gap-1.5" aria-hidden="true">
            <span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" />
          </span>
          <span className="ml-2 truncate font-mono text-2xs text-subtle">run · incident-triage · illustration</span>
        </div>
        <div className="flex items-center gap-1">
          <button onClick={() => setPlaying((p) => !p)} aria-label={playing ? "Pause animation" : "Play animation"}
                  className="rounded-md p-1.5 text-subtle transition-colors hover:bg-surface-raised hover:text-foreground">
            {playing ? <Pause className="size-3.5" /> : <Play className="size-3.5" />}
          </button>
          <button onClick={() => { setPlaying(false); setStep((s) => (s + 1) % STAGES.length); }} aria-label="Next step"
                  className="rounded-md p-1.5 text-subtle transition-colors hover:bg-surface-raised hover:text-foreground">
            <SkipForward className="size-3.5" />
          </button>
        </div>
      </div>

      <div className="grid md:grid-cols-[1fr_248px]">
        <div className="relative min-w-0">
          <div aria-hidden="true" className="pointer-events-none absolute inset-0 bg-dots opacity-50 [mask-image:radial-gradient(ellipse_at_center,black_30%,transparent_78%)]" />
          {/* On a phone the diagram keeps a readable size and scrolls sideways inside its frame. */}
          <div className="overflow-x-auto" tabIndex={0} role="group" aria-label="Runtime diagram (scrolls sideways on small screens)">
          <svg viewBox="-70 0 830 400" className="relative w-full min-w-[660px]" role="img"
               aria-label={`Runtime illustration, step ${step + 1} of ${STAGES.length}: ${st.caption}. Inputs: a text message, an image, a PDF and an audio recording.`}>
            <defs>
              <linearGradient id="hero-edge" x1="0" x2="1">
                <stop offset="0" stopColor="#8b5cf6" /><stop offset="0.5" stopColor="#3b82f6" /><stop offset="1" stopColor="#22d3ee" />
              </linearGradient>
              <filter id="hero-soft" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="12" /></filter>
            </defs>

            {/* worker lane: who holds the lease */}
            <g transform="translate(18 20)">
              <text x="0" y="-4" className="fill-subtle font-mono text-[8.5px] uppercase tracking-[0.16em]">workers · lease</text>
              {(["a", "b"] as const).map((w, i) => {
                const owner = st.worker === w;
                const dead = w === "a" && (st.worker === "crash" || st.worker === "b");
                return (
                  <g key={w} transform={`translate(${i * 150} 6)`} className={dead ? "kind-bad" : owner ? (w === "b" ? "kind-recover" : "kind-agent") : "kind-run"}>
                    <rect width="140" height="30" rx="9" className={cn("fill-surface transition-all duration-slow", owner || dead ? "stroke-kind/70" : "stroke-border-strong/70")} />
                    {owner && !dead && <circle cx="15" cy="15" r="7" className="fill-kind/25 motion-safe:animate-pulse" />}
                    <circle cx="15" cy="15" r="3.5" className={cn("transition-all duration-slow", owner || dead ? "fill-kind" : "fill-border-strong")} />
                    <text x="27" y="19" className="fill-foreground font-mono text-[10px]">worker-{w}</text>
                    <text x="131" y="19" textAnchor="end" className={cn("font-mono text-[9px]", dead || owner ? "fill-kind" : "fill-subtle")}>
                      {dead ? "lease expired" : owner ? `token ${w === "a" ? 1 : 2}` : "standby"}
                    </text>
                  </g>
                );
              })}
            </g>

            {/* inputs: a message and attached files enter with the request */}
            <g className="kind-input">
              <text x={IN_X} y={132} className="fill-subtle font-mono text-[8.5px] uppercase tracking-[0.16em]">inputs</text>
              {INPUTS.map(({ kind, y }, k) => {
                const Glyph = DATA_KIND[kind].icon;
                const d = inputPath(y);
                const entering = step === 0;
                return (
                  <g key={kind}>
                    <path d={d} fill="none" strokeWidth="1.3" className={cn("transition-all duration-slow", entering ? "stroke-kind/60" : "stroke-kind/25")} />
                    {entering && flowing && (
                      <circle r="2.4" className="edge-packet" opacity="0">
                        <animateMotion dur={`${PACKET_DUR}s`} begin={`${-(k * PACKET_DUR) / 4}s`} repeatCount="indefinite" path={d} />
                        <animate attributeName="opacity" dur={`${PACKET_DUR}s`} begin={`${-(k * PACKET_DUR) / 4}s`} repeatCount="indefinite" values="0;1;1;0" keyTimes="0;0.15;0.8;1" />
                      </circle>
                    )}
                    <rect x={IN_X} y={y - IN_H / 2} width={IN_W} height={IN_H} rx="8"
                          className={cn("fill-surface-raised transition-all duration-slow", entering ? "stroke-kind/70" : "stroke-border-strong/70")} />
                    <Glyph x={IN_X + 6} y={y - 6} width={12} height={12} className="text-kind" aria-hidden="true" />
                    <text x={IN_X + 22} y={y + 3} className="fill-muted-foreground font-mono text-[8px]">{DATA_KIND[kind].label}</text>
                  </g>
                );
              })}
            </g>

            {/* edges */}
            {EDGES.map(([s, t]) => {
              const live = st.packets.some(([a, b]) => a === s && b === t);
              const travelled = stateOf(t) !== "idle";
              const d = edgePath(s, t);
              return (
                <g key={`${s}-${t}`} className={`kind-${NODES[s].kind}`}>
                  <path d={d} fill="none" strokeWidth="1.5" className={cn("transition-all duration-slow", travelled ? "stroke-kind/45" : "stroke-border-strong/60")} />
                  {live && <path d={d} fill="none" stroke="url(#hero-edge)" strokeWidth="2" strokeLinecap="round" strokeDasharray="5 7" className="animate-dash-flow" />}
                  {live && flowing && [0, 1, 2].map((k) => (
                    <circle key={`${step}-${k}`} r={k === 0 ? 3.4 : 2.4} className="edge-packet" opacity="0">
                      <animateMotion dur={`${PACKET_DUR}s`} begin={`${-(k * PACKET_DUR) / 3}s`} repeatCount="indefinite" path={d} calcMode="spline" keyTimes="0;1" keySplines="0.45 0 0.2 1" />
                      <animate attributeName="opacity" dur={`${PACKET_DUR}s`} begin={`${-(k * PACKET_DUR) / 3}s`} repeatCount="indefinite" values="0;1;1;0" keyTimes="0;0.15;0.8;1" />
                    </circle>
                  ))}
                </g>
              );
            })}

            {/* model selection under the router */}
            <g transform={`translate(${P.router[0] - 54} ${P.router[1] + 40})`} className="kind-router">
              <path d="M54,-14 V0" strokeWidth="1.2" strokeDasharray="2 3" className={cn("transition-all duration-slow", st.model ? "stroke-kind/70" : "stroke-border-strong/50")} />
              {(["strong", "light"] as const).map((m, i) => {
                const chosen = st.model === m;
                return (
                  <g key={m} transform={`translate(0 ${i * 24})`}>
                    <rect width="108" height="20" rx="6" className={cn("transition-all duration-slow", chosen ? "fill-kind/15 stroke-kind/70" : "fill-surface stroke-border-strong/60")} />
                    <text x="8" y="13.5" className={cn("font-mono text-[9px]", chosen ? "fill-foreground" : "fill-muted-foreground")}>{m} model</text>
                    <rect x="76" y="7" width="24" height="6" rx="3" className="fill-border" />
                    <rect x="76" y="7" width={st.model ? (m === "strong" ? 20 : 12) : 0} height="6" rx="3" className={cn("transition-all duration-slower", m === "strong" ? "fill-kind" : "fill-cyan")} />
                  </g>
                );
              })}
            </g>

            {/* checkpoint store */}
            <g transform="translate(416 362)" className="kind-recover">
              <rect width="124" height="24" rx="7" className={cn("fill-surface transition-all duration-slow", st.checkpoints > 0 ? "stroke-kind/60" : "stroke-border-strong/60")} />
              <text x="10" y="15.5" className="fill-muted-foreground font-mono text-[9px]">checkpoints</text>
              {[0, 1].map((k) => (
                <rect key={k} x={84 + k * 14} y="8" width="9" height="8" rx="2"
                      className={cn("transition-all duration-slow", k < st.checkpoints ? "fill-kind" : "fill-border")} />
              ))}
            </g>

            {/* nodes */}
            {(Object.keys(P) as NodeId[]).map((n) => {
              const [x, y] = P[n];
              const meta = NODES[n];
              const s = stateOf(n);
              const lost = st.worker === "crash" && n === "b";
              const Icon = meta.icon;
              return (
                <g key={n} transform={`translate(${x - W / 2} ${y - H / 2})`} className={`kind-${meta.kind}`}>
                  {s === "active" && <rect x="-6" y="-6" width={W + 12} height={H + 12} rx="16" filter="url(#hero-soft)" className="fill-kind/30 motion-safe:animate-pulse" />}
                  <rect width={W} height={H} rx="12" strokeWidth={s === "idle" ? 1 : 1.5}
                        strokeDasharray={lost ? "4 3" : undefined}
                        className={cn("fill-surface-raised transition-all duration-slow",
                          lost ? "stroke-destructive" : s === "active" ? "stroke-kind" : s === "reused" ? "stroke-cyan" : s === "done" ? "stroke-success/55" : "stroke-border-strong/70")} />
                  <rect x="9" y="13" width="26" height="26" rx="8" className="fill-kind/15 stroke-kind/30" />
                  <Icon x={15} y={19} width={14} height={14} className="text-kind" aria-hidden="true" />
                  <text x="43" y="24" className="fill-foreground text-[11.5px] font-medium">{meta.title}</text>
                  <text x="43" y="38" className="fill-subtle font-mono text-[9px]">{meta.sub}</text>
                  {s === "done" && (
                    <g transform={`translate(${W - 15} 8)`}>
                      <g className="animate-pop-in" style={{ transformBox: "fill-box", transformOrigin: "center" }}>
                        <circle cx="4" cy="4" r="6.5" className="fill-success/20" />
                        <Check x={0} y={0} width={8} height={8} strokeWidth={3.5} className="text-success" aria-hidden="true" />
                      </g>
                    </g>
                  )}
                  {s === "active" && <circle cx={W - 11} cy="12" r="3.2" className="fill-kind motion-safe:animate-pulse" />}
                  {s === "reused" && <text x={W / 2} y={H + 14} textAnchor="middle" className="fill-cyan font-mono text-[9px]">checkpoint reused</text>}
                  {lost && <text x={W / 2} y={H + 14} textAnchor="middle" className="fill-destructive font-mono text-[9px]">interrupted</text>}
                </g>
              );
            })}
          </svg>
          </div>

          <div className="relative border-t border-border px-4 py-3" aria-live="polite">
            <div className="flex items-baseline gap-2">
              <span className="font-mono text-2xs text-accent-foreground">{String(step + 1).padStart(2, "0")}<span className="text-subtle">/{String(STAGES.length).padStart(2, "0")}</span></span>
              <span className="text-sm font-medium text-foreground">{st.caption}</span>
            </div>
            <p className="mt-1 min-h-[2.5rem] text-xs leading-relaxed text-muted-foreground">{st.detail}</p>
          </div>
        </div>

        <aside className="hidden border-l border-border bg-background/40 md:flex md:flex-col" aria-label="Illustrative trace events">
          <div className="flex items-center justify-between border-b border-border px-3 py-2">
            <span className="font-mono text-2xs uppercase tracking-[0.14em] text-subtle">trace</span>
            <span className="inline-flex items-center gap-1.5 font-mono text-2xs text-muted-foreground">
              <span className={cn("size-1.5 rounded-full", playing ? "bg-success motion-safe:animate-pulse" : "bg-subtle")} />{playing ? "streaming" : "paused"}
            </span>
          </div>
          <ol className="flex flex-1 flex-col gap-0.5 overflow-hidden p-2">
            {events.slice(-12).map(({ kind, text, i }, k, arr) => {
              const style = EVENT_STYLE[kind];
              return (
                <li key={`${text}-${i}`} className={cn("flex items-center gap-2 rounded-md px-1.5 py-1", style.cls, k === arr.length - 1 && "animate-event-in")}>
                  <span className="w-[52px] shrink-0 rounded bg-kind/15 px-1 py-px text-center font-mono text-[8.5px] font-medium tracking-wider text-kind">{style.tag}</span>
                  <span className={cn("truncate font-mono text-[10px] leading-tight", k === arr.length - 1 ? "text-foreground" : "text-muted-foreground")}>{text}</span>
                </li>
              );
            })}
          </ol>
        </aside>
      </div>

      <div className="flex gap-1 border-t border-border px-3 py-1" role="group" aria-label="Illustration steps">
        {STAGES.map((s, i) => (
          <button key={s.caption} type="button" aria-label={`Step ${i + 1}: ${s.caption}`} aria-current={i === step ? "step" : undefined}
                  onClick={() => { setPlaying(false); setStep(i); }}
                  className="group flex h-6 flex-1 items-center">
            <span className={cn("h-[3px] w-full rounded-full transition-colors duration-slow group-hover:bg-violet/70", i < step ? "bg-violet/55" : i === step ? "bg-violet" : "bg-border")} />
          </button>
        ))}
      </div>
    </div>
  );
}
