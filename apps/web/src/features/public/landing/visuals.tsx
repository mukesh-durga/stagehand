/**
 * Small explanatory visuals for the landing page sections.
 *
 * Each one explains a mechanism. Where a number appears it is a measured
 * result with its conditions (sources: docs/experiments.md, docs/routing.md,
 * docs/cancellation.md, docs/release/REAL_INFERENCE.md). Everything else is
 * labelled as an illustration. Motion runs only while the visual is on screen
 * and never under prefers-reduced-motion.
 */
import { Check, ShieldCheck, X } from "lucide-react";
import { useEffect, useState } from "react";

import { useReducedMotion } from "@/hooks/useReducedMotion";
import { useOnScreen } from "@/hooks/useReveal";
import { cn } from "@/lib/utils";

/** Step through `count` states while visible; hold the last one when motion is reduced. */
function useCycle(count: number, ms: number) {
  const reduced = useReducedMotion();
  const { ref, visible } = useOnScreen<HTMLDivElement>(0.35);
  const [i, setI] = useState(reduced ? count - 1 : 0);
  useEffect(() => {
    if (reduced) { setI(count - 1); return; }
    if (!visible) return;
    const t = window.setInterval(() => {
      if (document.visibilityState === "visible") setI((v) => (v + 1) % count);
    }, ms);
    return () => window.clearInterval(t);
  }, [count, ms, reduced, visible]);
  return { ref, i, visible, reduced };
}

/* ---------------------------------------------------------------- */
/* 01 Durable execution: leases, fencing tokens, checkpoints          */
/* ---------------------------------------------------------------- */
export function LeaseTimeline({ seen }: { seen: boolean }) {
  const grow = (delay: number) => ({
    className: cn("origin-left", seen ? "animate-bar-grow" : "opacity-0"),
    style: { animationDelay: `${delay}ms`, transformBox: "fill-box" as const },
  });
  return (
    <figure className="flex flex-col gap-2">
      <svg viewBox="0 0 520 190" className="w-full" role="img"
           aria-label="Illustration: worker-a holds the lease with fencing token 1 and checkpoints two steps, then crashes. After the lease expires worker-b takes over with token 2, reuses both checkpoints and finishes. A late write from token 1 is rejected.">
        {/* time axis */}
        <line x1="92" x2="508" y1="166" y2="166" className="stroke-border" />
        {[0, 1, 2, 3, 4].map((k) => (
          <g key={k} transform={`translate(${92 + k * 104} 166)`}>
            <line y2="4" className="stroke-border-strong" />
            <text y="16" textAnchor="middle" className="fill-subtle font-mono text-[8.5px]">t{k}</text>
          </g>
        ))}
        {/* lanes */}
        {[["worker-a", 34], ["worker-b", 84], ["checkpoints", 134]].map(([name, y]) => (
          <g key={name}>
            <text x="0" y={Number(y) + 4} className="fill-muted-foreground font-mono text-[9.5px]">{name}</text>
            <line x1="92" x2="508" y1={y} y2={y} strokeDasharray="2 5" className="stroke-border" />
          </g>
        ))}
        {/* worker-a: token 1, then crash */}
        <g className="kind-agent">
          <rect x="92" y="23" width="196" height="22" rx="6" {...grow(0)} className={cn("fill-kind/20 stroke-kind/60", grow(0).className)} />
          <text x="102" y="38" className="fill-foreground font-mono text-[9.5px]">lease · token 1</text>
        </g>
        <g className="kind-bad">
          <circle cx="288" cy="34" r="9" className={cn("fill-kind/20 stroke-kind transition-opacity duration-slow", seen ? "opacity-100" : "opacity-0")} style={{ transitionDelay: "650ms" }} />
          <X x={283} y={29} width={10} height={10} strokeWidth={3} className="text-kind" aria-hidden="true" />
          <text x="302" y="30" className="fill-kind font-mono text-[9px]">SIGKILL</text>
          <text x="302" y="42" className="fill-subtle font-mono text-[8.5px]">lease stops renewing</text>
          {/* a stale write from token 1 is refused */}
          <path d="M440,34 V60" strokeDasharray="3 3" className="stroke-kind/70" />
          <text x="446" y="38" className="fill-kind font-mono text-[8.5px]">stale write</text>
          <text x="446" y="49" className="fill-subtle font-mono text-[8.5px]">rejected</text>
        </g>
        {/* worker-b: token 2 */}
        <g className="kind-recover">
          <rect x="352" y="73" width="156" height="22" rx="6" {...grow(900)} className={cn("fill-kind/20 stroke-kind/60", grow(900).className)} />
          <text x="362" y="88" className="fill-foreground font-mono text-[9.5px]">lease · token 2</text>
          <path d="M288,45 C288,84 320,84 352,84" fill="none" strokeDasharray="3 4" className="stroke-kind/60" />
          <text x="296" y="100" className="fill-subtle font-mono text-[8.5px]">expires</text>
        </g>
        {/* checkpoints: written by a, reused by b */}
        {[[150, "triage"], [246, "search"]].map(([x, name], k) => (
          <g key={name} transform={`translate(${x} 134)`} className="kind-ok">
            <rect x="-6" y="-6" width="12" height="12" rx="2.5" transform="rotate(45)" className={cn("fill-kind transition-opacity duration-slow", seen ? "opacity-100" : "opacity-0")}
                  style={{ transitionDelay: `${300 + k * 200}ms` }} />
            <text y="-14" textAnchor="middle" className="fill-muted-foreground font-mono text-[8.5px]">{name}</text>
          </g>
        ))}
        <g className="kind-recover">
          <path d="M150,134 H246 M246,134 C320,134 330,95 372,95" fill="none" strokeDasharray="2 4" className="stroke-kind/70" />
          <text x="318" y="138" className="fill-kind font-mono text-[8.5px]">reused, not re-run</text>
        </g>
        <g transform="translate(468 134)" className="kind-ok">
          <rect x="-6" y="-6" width="12" height="12" rx="2.5" transform="rotate(45)" className={cn("fill-kind transition-opacity duration-slow", seen ? "opacity-100" : "opacity-0")}
                style={{ transitionDelay: "1500ms" }} />
          <text y="-14" textAnchor="middle" className="fill-muted-foreground font-mono text-[8.5px]">research</text>
        </g>
      </svg>
      <figcaption className="text-2xs text-subtle">Illustration of the recovery sequence. The measured result is below.</figcaption>
    </figure>
  );
}

/* ---------------------------------------------------------------- */
/* 02 Model routing: the measured comparison, including the loss      */
/* ---------------------------------------------------------------- */
export function RoutingResult({ seen }: { seen: boolean }) {
  const rows = [
    { name: "Always strong", value: 0.844, note: "qwen2.5:3b on every step", tone: "bg-muted-foreground/70" },
    { name: "Best learning policy", value: 0.826, note: "sliding-window UCB", tone: "bg-violet" },
  ];
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-3" role="img" aria-label="Online reward over 80 real steps: always strong 0.844, best learning policy 0.826.">
        <span className="font-mono text-2xs uppercase tracking-[0.14em] text-subtle">online · 80 real steps · mean reward</span>
        {rows.map((r, k) => (
          <div key={r.name} className="flex flex-col gap-1.5">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-sm text-foreground">{r.name} <span className="text-xs text-subtle">· {r.note}</span></span>
              <span className="font-mono text-sm tabular-nums text-foreground">{r.value.toFixed(3)}</span>
            </div>
            <div className="h-2 overflow-hidden rounded-full bg-surface-overlay">
              <div className={cn("h-full origin-left rounded-full", r.tone, seen ? "animate-bar-grow" : "opacity-0")}
                   style={{ width: `${r.value * 100}%`, animationDelay: `${k * 160}ms` }} />
            </div>
          </div>
        ))}
      </div>
      <ul className="flex flex-col gap-2 text-sm">
        <li className="flex items-start gap-2.5">
          <X className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden="true" />
          <span className="text-muted-foreground"><span className="text-foreground">Learning did not win online.</span> No policy beat always-strong in this experiment, and the product says so.</span>
        </li>
        <li className="flex items-start gap-2.5">
          <Check className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
          <span className="text-muted-foreground"><span className="text-foreground">Offline replay: 95.0% of the strong model’s quality at 26% lower latency</span> on 82 held-out synthetic tasks (production UCB policy).</span>
        </li>
      </ul>
    </div>
  );
}

/* ---------------------------------------------------------------- */
/* 03 Dynamic tool calling: the bounded agent loop                    */
/* ---------------------------------------------------------------- */
const LOOP = [
  { tag: "MODEL", cls: "kind-agent", text: "asks for calculator(expression)" },
  { tag: "GUARD", cls: "kind-ok", text: "tool is on this node’s allowlist" },
  { tag: "GUARD", cls: "kind-ok", text: "arguments match the input schema" },
  { tag: "TOOL", cls: "kind-tool", text: "calculator → result, receipt saved" },
  { tag: "MODEL", cls: "kind-agent", text: "answers using the result" },
];

export function ToolLoop() {
  const { ref, i } = useCycle(LOOP.length, 1100);
  return (
    <div ref={ref} className="flex flex-col gap-2">
      <ol className="flex flex-col gap-1" aria-label="Illustration: one pass of the agent loop">
        {LOOP.map((s, k) => (
          <li key={s.text} className={cn("flex items-center gap-2.5 rounded-lg border px-2.5 py-1.5 transition-all duration-slow", s.cls,
            k === i ? "border-kind/40 bg-kind/[0.08]" : "border-transparent", k > i && "opacity-45")}>
            <span className="w-12 shrink-0 rounded bg-kind/15 py-px text-center font-mono text-[9px] font-medium tracking-wider text-kind">{s.tag}</span>
            <span className="truncate font-mono text-xs text-muted-foreground">{s.text}</span>
            {k < i && <Check className="ml-auto size-3.5 shrink-0 text-success" aria-hidden="true" />}
          </li>
        ))}
      </ol>
      <p className="flex items-center gap-2 text-2xs text-subtle">
        <ShieldCheck className="size-3.5 text-accent-foreground" aria-hidden="true" />
        Illustration. A request for a tool that is not allowlisted is rejected and traced.
      </p>
    </div>
  );
}

/* ---------------------------------------------------------------- */
/* 04 Distributed execution: stream lanes feeding a worker fleet      */
/* ---------------------------------------------------------------- */
export function StreamLanes() {
  const reduced = useReducedMotion();
  const { ref, visible } = useOnScreen<HTMLDivElement>(0.3);
  const flowing = visible && !reduced;
  const lanes = [40, 76];
  const workers = [22, 58, 94];
  return (
    <div ref={ref} data-offscreen={!visible}>
      <svg viewBox="0 0 320 120" className="w-full" role="img"
           aria-label="Illustration: runs wait on two Redis stream lanes, standard and long; any worker in the consumer group claims the next run with a lease.">
        <text x="0" y="14" className="fill-subtle font-mono text-[8.5px] uppercase tracking-[0.14em]">redis streams</text>
        <text x="320" y="14" textAnchor="end" className="fill-subtle font-mono text-[8.5px] uppercase tracking-[0.14em]">workers</text>
        {lanes.map((y, k) => (
          <g key={y} className={k === 0 ? "kind-input" : "kind-router"}>
            <rect x="0" y={y - 11} width="150" height="22" rx="6" className="fill-surface-raised stroke-border-strong/70" />
            <text x="10" y={y + 3.5} className="fill-muted-foreground font-mono text-[9px]">{k === 0 ? "standard" : "long"}</text>
            {[0, 1, 2, 3].map((j) => <rect key={j} x={84 + j * 15} y={y - 5} width="10" height="10" rx="2.5" className="fill-kind/55" />)}
          </g>
        ))}
        {workers.map((y, k) => {
          const from = lanes[k === 2 ? 1 : 0];
          const d = `M150,${from} C200,${from} 200,${y} 244,${y}`;
          return (
            <g key={y} className="kind-agent">
              <path d={d} fill="none" className="stroke-border-strong/70" strokeWidth="1.3" />
              {flowing && (
                <circle r="2.6" className="edge-packet" opacity="0">
                  <animateMotion dur="1.8s" begin={`${-k * 0.6}s`} repeatCount="indefinite" path={d} />
                  <animate attributeName="opacity" dur="1.8s" begin={`${-k * 0.6}s`} repeatCount="indefinite" values="0;1;1;0" keyTimes="0;0.15;0.8;1" />
                </circle>
              )}
              <rect x="244" y={y - 12} width="76" height="24" rx="7" className="fill-surface-raised stroke-kind/45" />
              <circle cx="256" cy={y} r="3" className="fill-kind motion-safe:animate-pulse" />
              <text x="266" y={y + 3.5} className="fill-foreground font-mono text-[9px]">worker-{k + 1}</text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/* ---------------------------------------------------------------- */
/* 06 Local inference: the models this was verified with              */
/* ---------------------------------------------------------------- */
const LOCAL_MODELS = [
  { name: "qwen2.5:0.5b", role: "light", ms: 152, cls: "kind-input" },
  { name: "qwen2.5:3b", role: "strong", ms: 419, cls: "kind-agent" },
  { name: "llama3.2:3b", role: "judge", ms: 2649, cls: "kind-router" },
];

export function LocalModels({ seen }: { seen: boolean }) {
  const max = Math.max(...LOCAL_MODELS.map((m) => m.ms));
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between font-mono text-2xs text-subtle">
        <span>$ ollama list</span>
        <span className="inline-flex items-center gap-1.5 text-success"><span className="size-1.5 rounded-full bg-success" />free · local</span>
      </div>
      <ul className="flex flex-col gap-2.5">
        {LOCAL_MODELS.map((m, k) => (
          <li key={m.name} className={cn("flex flex-col gap-1", m.cls)}>
            <div className="flex items-baseline justify-between gap-2">
              <span className="font-mono text-xs text-foreground">{m.name} <span className="text-subtle">· {m.role}</span></span>
              <span className="font-mono text-xs tabular-nums text-muted-foreground">{m.ms >= 1000 ? `${(m.ms / 1000).toFixed(1)} s` : `${m.ms} ms`}</span>
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-surface-overlay">
              <div className={cn("h-full origin-left rounded-full bg-kind/80", seen ? "animate-bar-grow" : "opacity-0")}
                   style={{ width: `${Math.max(6, (m.ms / max) * 100)}%`, animationDelay: `${k * 140}ms` }} />
            </div>
          </li>
        ))}
      </ul>
      <p className="text-2xs leading-relaxed text-subtle">One short generation each through the full runtime, warm models, one Apple M3 Pro laptop (2026-12-03). Not a benchmark.</p>
    </div>
  );
}

/* ---------------------------------------------------------------- */
/* 07 Runtime governance: budgets reserved before each call           */
/* ---------------------------------------------------------------- */
const BUDGETS = [
  { name: "tokens", used: 0.72, reserved: 0.2, label: "1,440 + 400 reserved / 2,000" },
  { name: "agent steps", used: 0.5, reserved: 0, label: "3 / 6" },
  { name: "wall time", used: 0.34, reserved: 0, label: "10.2 s / 30 s" },
];

export function BudgetMeters({ seen }: { seen: boolean }) {
  return (
    <div className="flex flex-col gap-3" role="img" aria-label="Illustration: a run's token budget with 72 percent used and a further 20 percent reserved for the next call, plus step and time limits.">
      {BUDGETS.map((b, k) => (
        <div key={b.name} className="flex flex-col gap-1.5">
          <div className="flex items-baseline justify-between">
            <span className="font-mono text-2xs uppercase tracking-[0.14em] text-subtle">{b.name}</span>
            <span className="font-mono text-2xs tabular-nums text-muted-foreground">{b.label}</span>
          </div>
          <div className="relative flex h-2 gap-0.5 overflow-hidden rounded-full bg-surface-overlay">
            <div className={cn("h-full origin-left rounded-full bg-violet", seen ? "animate-bar-grow" : "opacity-0")} style={{ width: `${b.used * 100}%`, animationDelay: `${k * 140}ms` }} />
            {b.reserved > 0 && (
              <div className={cn("h-full origin-left rounded-full bg-warning/80", seen ? "animate-bar-grow" : "opacity-0")} style={{ width: `${b.reserved * 100}%`, animationDelay: `${k * 140 + 400}ms` }} />
            )}
          </div>
        </div>
      ))}
      <p className="rounded-lg border border-warning/25 bg-warning/[0.06] px-2.5 py-1.5 font-mono text-2xs text-warning">
        next call needs 700 tokens → refused before it is sent
      </p>
      <p className="text-2xs text-subtle">Illustration of a reservation. Limits also cover cost for priced providers.</p>
    </div>
  );
}

/* ---------------------------------------------------------------- */
/* 08 Developer integrations: a signed inbound webhook                */
/* ---------------------------------------------------------------- */
export function WebhookSnippet() {
  return (
    <pre tabIndex={0} aria-label="Example: a signed webhook starts a run"
         className="overflow-x-auto rounded-lg border border-border bg-background/70 p-4 font-mono text-[11.5px] leading-[1.7] text-muted-foreground">
      <span className="text-subtle"># a signed event starts a run; a replayed id does not start a second one{"\n"}</span>
      <span className="text-accent-foreground">POST</span> /hooks/<span className="text-cyan">{"{endpoint_id}"}</span>{"\n"}
      X-Stagehand-Event-Id: <span className="text-foreground">evt_7f3a…</span>{"\n"}
      X-Stagehand-Timestamp: <span className="text-foreground">1796256000</span>{"\n"}
      X-Stagehand-Signature: <span className="text-foreground">v1=</span><span className="text-subtle">hex(HMAC-SHA256(secret, "ts.body"))</span>{"\n\n"}
      <span className="text-subtle"># connectors are versioned and declare their safety class{"\n"}</span>
      {"{"} <span className="text-cyan">"connector"</span>: <span className="text-foreground">"helpdesk@1"</span>, <span className="text-cyan">"idempotency"</span>: <span className="text-foreground">"key"</span> {"}"}
    </pre>
  );
}
