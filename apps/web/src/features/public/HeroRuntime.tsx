import { Pause, Play, SkipForward } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

/**
 * Hero illustration: one run through the runtime, step by step.
 *
 * It explains the mechanism (Phase 30), and it is an ILLUSTRATION: the event
 * names and order match what the engine emits for this kind of run, but the
 * numbers here are not measurements and nothing is executed. Controls:
 * play/pause and step; it pauses when off-screen or the tab is hidden, and
 * does not auto-play under prefers-reduced-motion.
 */

type NodeId = "req" | "queue" | "router" | "a" | "b" | "tool" | "out";
const P: Record<NodeId, [number, number]> = {
  req: [62, 200], queue: [178, 200], router: [300, 200], a: [440, 118], b: [440, 282], tool: [580, 58], out: [660, 200],
};
const EDGES: [NodeId, NodeId][] = [["req", "queue"], ["queue", "router"], ["router", "a"], ["router", "b"], ["a", "tool"], ["a", "out"], ["b", "out"]];

interface Stage {
  caption: string;
  detail: string;
  active: NodeId[];
  done: NodeId[];
  packets: [NodeId, NodeId][];
  worker: "a" | "b" | "crash";
  model?: "strong" | "light";
  events: string[];
  reused?: NodeId[];
}

const STAGES: Stage[] = [
  { caption: "A request arrives", detail: "POST /workflows/{id}/run commits the run (transactional outbox) and returns 202 at once.",
    active: ["req"], done: [], packets: [["req", "queue"]], worker: "a", events: ["run_created · queued"] },
  { caption: "Durable queue", detail: "The run waits on a Redis stream lane. A worker claims it with a lease (fencing token 1).",
    active: ["queue"], done: ["req"], packets: [["queue", "router"]], worker: "a", events: ["run_started · worker-a · token 1"] },
  { caption: "The router picks a model", detail: "UCB scores each model from evaluated history and picks the strong one for this step.",
    active: ["router"], done: ["req", "queue"], packets: [], worker: "a", model: "strong", events: ["routing_decision · strong model"] },
  { caption: "Agents run in parallel", detail: "Independent branches execute concurrently, each with its own budget reservation.",
    active: ["a", "b"], done: ["req", "queue", "router"], packets: [["router", "a"], ["router", "b"]], worker: "a", model: "strong",
    events: ["node_started · triage", "node_started · research"] },
  { caption: "A dynamic tool call", detail: "The triage agent chooses an allowlisted tool at run time. The call is traced and receipted.",
    active: ["tool", "b"], done: ["req", "queue", "router"], packets: [["a", "tool"]], worker: "a", model: "strong",
    events: ["tool_called · search", "tool_completed · 1 receipt", "checkpoint · triage"] },
  { caption: "The worker crashes", detail: "worker-a dies mid-run. Its lease stops renewing, and its unfinished branch is lost with it.",
    active: [], done: ["req", "queue", "router", "a", "tool"], packets: [], worker: "crash", model: "strong",
    events: ["lease expired · worker-a"] },
  { caption: "Another worker recovers", detail: "worker-b acquires the run with fencing token 2. The checkpointed branch is reused, not re-executed; stale writes from token 1 are rejected.",
    active: ["b"], done: ["req", "queue", "router", "a", "tool"], packets: [], worker: "b", model: "strong", reused: ["a", "tool"],
    events: ["run_recovered · worker-b · token 2", "checkpoint reused · triage", "node_started · research"] },
  { caption: "Completed, exactly once per effect", detail: "Both branches join at the output. The tool's receipt prevents a duplicate side effect.",
    active: ["out"], done: ["req", "queue", "router", "a", "b", "tool"], packets: [["a", "out"], ["b", "out"]], worker: "b", model: "strong",
    reused: ["a", "tool"], events: ["node_completed · output", "run_completed · 2 attempts"] },
];

const LABELS: Record<NodeId, [string, string]> = {
  req: ["Request", "POST /run"], queue: ["Queue", "durable stream"], router: ["Router", "UCB policy"],
  a: ["Agent", "triage"], b: ["Agent", "research"], tool: ["Tool", "search"], out: ["Output", "join"],
};

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(() => typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const on = () => setReduced(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return reduced;
}

export function HeroRuntime({ className }: { className?: string }) {
  const reduced = usePrefersReducedMotion();
  const [step, setStep] = useState(0);
  const [playing, setPlaying] = useState(!reduced);
  const [visible, setVisible] = useState(true);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => setPlaying(!reduced), [reduced]);
  useEffect(() => {
    const el = root.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), { threshold: 0.2 });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  useEffect(() => {
    if (!playing || !visible) return;
    const t = window.setInterval(() => {
      if (document.visibilityState === "visible") setStep((s) => (s + 1) % STAGES.length);
    }, step === STAGES.length - 1 ? 3600 : 2400);
    return () => window.clearInterval(t);
  }, [playing, visible, step]);

  const st = STAGES[step];
  const events = STAGES.slice(0, step + 1).flatMap((s, i) => s.events.map((e) => ({ e, i })));
  const stateOf = (n: NodeId) => (st.reused?.includes(n) ? "reused" : st.active.includes(n) ? "active" : st.done.includes(n) ? "done" : "idle");

  return (
    <div ref={root} className={cn("relative overflow-hidden rounded-2xl border border-border bg-surface-sunken/80 shadow-e3", className)}>
      <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2">
          <span className="flex gap-1.5" aria-hidden="true">
            <span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" /><span className="size-2.5 rounded-full bg-border-strong" />
          </span>
          <span className="ml-2 font-mono text-2xs text-subtle">run · incident-triage · illustration</span>
        </div>
        <div className="flex items-center gap-1">
          <button onClick={() => setPlaying((p) => !p)} aria-label={playing ? "Pause animation" : "Play animation"}
                  className="rounded-md p-1.5 text-subtle hover:bg-surface-raised hover:text-foreground">
            {playing ? <Pause className="size-3.5" /> : <Play className="size-3.5" />}
          </button>
          <button onClick={() => { setPlaying(false); setStep((s) => (s + 1) % STAGES.length); }} aria-label="Next step"
                  className="rounded-md p-1.5 text-subtle hover:bg-surface-raised hover:text-foreground">
            <SkipForward className="size-3.5" />
          </button>
        </div>
      </div>

      <div className="grid md:grid-cols-[1fr_230px]">
        <div className="relative">
          <svg viewBox="0 0 720 360" className="w-full" role="img"
               aria-label={`Runtime illustration, step ${step + 1} of ${STAGES.length}: ${st.caption}`}>
            <defs>
              <linearGradient id="hero-edge" x1="0" x2="1">
                <stop offset="0" stopColor="#8b5cf6" /><stop offset="1" stopColor="#22d3ee" />
              </linearGradient>
              <radialGradient id="hero-glow"><stop offset="0" stopColor="#8b5cf6" stopOpacity="0.35" /><stop offset="1" stopColor="#8b5cf6" stopOpacity="0" /></radialGradient>
            </defs>
            {/* worker lane */}
            <g transform="translate(18 18)">
              {(["a", "b"] as const).map((w, i) => {
                const owner = st.worker === w;
                const dead = w === "a" && (st.worker === "crash" || st.worker === "b");
                return (
                  <g key={w} transform={`translate(${i * 146} 0)`}>
                    <rect width="136" height="30" rx="8" fill="#0f0f12"
                          stroke={dead ? "#f43f5e" : owner ? "#8b5cf6" : "#27272a"} strokeOpacity={dead ? 0.7 : 1} className="transition-all duration-slow" />
                    <circle cx="14" cy="15" r="4" fill={dead ? "#f43f5e" : owner ? "#a78bfa" : "#3f3f46"} className={owner && !dead ? "animate-pulse" : undefined} />
                    <text x="24" y="19" className="fill-[#d4d4d8] font-mono text-[10px]">worker-{w}</text>
                    <text x="128" y="19" textAnchor="end" className="fill-[#71717a] font-mono text-[9px]">
                      {dead ? "down" : owner ? `token ${w === "a" ? 1 : 2}` : "idle"}
                    </text>
                  </g>
                );
              })}
            </g>
            {/* edges */}
            {EDGES.map(([s, t]) => {
              const live = st.packets.some(([a, b]) => a === s && b === t);
              const [x1, y1] = P[s], [x2, y2] = P[t];
              return (
                <g key={`${s}-${t}`}>
                  <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="#27272a" strokeWidth="1.5" />
                  {live && <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="url(#hero-edge)" strokeWidth="2" strokeDasharray="6 6" className="animate-dash-flow" />}
                </g>
              );
            })}
            {/* packets */}
            {st.packets.map(([s, t]) => (
              <circle key={`${step}-${s}-${t}`} r="5" fill="#c4b5fd" className="hero-packet"
                      style={{ ["--from-x" as string]: `${P[s][0]}px`, ["--from-y" as string]: `${P[s][1]}px`, ["--to-x" as string]: `${P[t][0]}px`, ["--to-y" as string]: `${P[t][1]}px` }} />
            ))}
            {/* nodes */}
            {(Object.keys(P) as NodeId[]).map((n) => {
              const [x, y] = P[n];
              const s = stateOf(n);
              const lost = st.worker === "crash" && n === "b";
              const stroke = lost ? "#f43f5e" : s === "active" ? "#8b5cf6" : s === "reused" ? "#22d3ee" : s === "done" ? "#10b981" : "#2e2e33";
              return (
                <g key={n} transform={`translate(${x} ${y})`}>
                  {s === "active" && <circle r="46" fill="url(#hero-glow)" />}
                  <rect x="-50" y="-24" width="100" height="48" rx="11" fill="#111114" stroke={stroke} strokeWidth={s === "idle" ? 1 : 1.6}
                        className="transition-[stroke] duration-slow" />
                  <text y="-3" textAnchor="middle" className="fill-[#f4f4f5] text-[11px] font-medium">{LABELS[n][0]}</text>
                  <text y="12" textAnchor="middle" className="fill-[#8b8b94] font-mono text-[9px]">{LABELS[n][1]}</text>
                  {s !== "idle" && (
                    <circle cx="40" cy="-14" r="3.5" fill={stroke} className={s === "active" ? "animate-pulse" : undefined} />
                  )}
                  {s === "reused" && <text y="38" textAnchor="middle" className="fill-[#22d3ee] font-mono text-[9px]">checkpoint reused</text>}
                  {lost && <text y="38" textAnchor="middle" className="fill-[#fb7185] font-mono text-[9px]">interrupted</text>}
                </g>
              );
            })}
            {/* model chips under the router */}
            <g transform={`translate(${P.router[0] - 50} ${P.router[1] + 34})`}>
              {(["strong", "light"] as const).map((m, i) => (
                <g key={m} transform={`translate(0 ${i * 22})`}>
                  <rect width="100" height="18" rx="5" fill={st.model === m ? "rgba(139,92,246,0.18)" : "#0f0f12"} stroke={st.model === m ? "#8b5cf6" : "#27272a"} className="transition-all duration-slow" />
                  <text x="8" y="12.5" className="fill-[#a1a1aa] font-mono text-[9px]">{m === "strong" ? "strong model" : "light model"}</text>
                  <rect x="70" y="6" width="22" height="6" rx="3" fill="#27272a" />
                  <rect x="70" y="6" width={st.model ? (m === "strong" ? 18 : 11) : 0} height="6" rx="3" fill={m === "strong" ? "#8b5cf6" : "#0ea5c6"} className="transition-all duration-slower" />
                </g>
              ))}
            </g>
            {/* checkpoint store */}
            <g transform="translate(386 330)">
              <rect width="108" height="22" rx="6" fill="#0f0f12" stroke={step >= 4 ? "#22d3ee" : "#27272a"} className="transition-all duration-slow" />
              <text x="54" y="15" textAnchor="middle" className="fill-[#a1a1aa] font-mono text-[9px]">checkpoints · {step >= 4 ? "1 saved" : "0"}</text>
            </g>
          </svg>
          <div className="border-t border-border px-4 py-3" aria-live="polite">
            <div className="flex items-baseline gap-2">
              <span className="font-mono text-2xs text-subtle">{String(step + 1).padStart(2, "0")}/{String(STAGES.length).padStart(2, "0")}</span>
              <span className="text-sm font-medium text-foreground">{st.caption}</span>
            </div>
            <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{st.detail}</p>
          </div>
        </div>
        <aside className="hidden border-l border-border md:flex md:flex-col" aria-label="Illustrative trace events">
          <div className="border-b border-border px-3 py-2 font-mono text-2xs uppercase tracking-wider text-subtle">trace · live</div>
          <ol className="flex flex-1 flex-col gap-1 overflow-hidden p-2">
            {events.slice(-11).map(({ e, i }, k, arr) => (
              <li key={`${e}-${i}`} className={cn("rounded-md px-2 py-1 font-mono text-[10.5px] leading-tight",
                k === arr.length - 1 ? "animate-event-in text-foreground" : "text-muted-foreground",
                e.includes("expired") && "text-destructive", e.includes("recovered") || e.includes("reused") ? "text-cyan" : "")}>
                {e}
              </li>
            ))}
          </ol>
        </aside>
      </div>
      <div className="flex gap-1 px-4 pb-3" aria-hidden="true">
        {STAGES.map((_, i) => (
          <span key={i} className={cn("h-0.5 flex-1 rounded-full transition-colors duration-slow", i <= step ? "bg-violet" : "bg-border")} />
        ))}
      </div>
    </div>
  );
}
