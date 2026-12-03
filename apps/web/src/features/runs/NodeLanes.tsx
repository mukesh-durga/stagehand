import { memo, useMemo, useState } from "react";

import { Card } from "@/components/ui/card";
import type { NodePhase, NodeRunState, NodeStates } from "@/lib/runTrace";
import { buildCallSpans, type CallSpan } from "@/lib/spans";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

/** Above this many nodes, lanes render in a scroll box (the DOM stays small). */
const MAX_VISIBLE = 400;
/** Model and tool calls are drawn under their node up to this many per node. */
const MAX_CALLS_PER_NODE = 12;
/** Past this many events the per-call rows are off by default (they can be turned on). */
const CALLS_DEFAULT_LIMIT = 4000;

const NO_SPANS: ReturnType<typeof buildCallSpans> = { byNode: new Map(), nodeType: new Map(), total: 0 };

type Kind = "input" | "agent" | "tool" | "router" | "output" | "vision" | "document" | "transcribe" | "retrieve" | "run";
const KIND_TAG: Record<Kind, string> = {
  input: "INPUT", agent: "AGENT", tool: "TOOL", router: "ROUTER", output: "OUTPUT",
  vision: "VISION", document: "DOC", transcribe: "SPEECH", retrieve: "SEARCH", run: "STEP",
};

function kindOf(s: NodeRunState, type: string | undefined): Kind {
  if (type && type !== "run" && type in KIND_TAG) return type as Kind;
  if (s.modelCalls > 0 || s.models.length > 0) return "agent";
  if (s.branch) return "router";
  if (s.toolCalls.length > 0) return "tool";
  return "run";
}

const PHASE_BAR: Record<NodePhase, string> = {
  running: "bg-kind/60 motion-safe:animate-pulse",
  completed: "bg-kind/80",
  reused: "border border-cyan/70 bg-cyan/20",
  failed: "bg-destructive/80",
  cancelled: "bg-muted-foreground/40",
  skipped: "border border-dashed border-muted-foreground/50 bg-transparent",
  needs_reconciliation: "bg-warning/75",
};

const SPAN_BAR: Record<CallSpan["status"], string> = {
  running: "bg-kind/55 motion-safe:animate-pulse",
  completed: "bg-kind/65",
  failed: "bg-destructive/75",
  reused: "border border-cyan/70 bg-cyan/25",
  rejected: "border border-destructive/70 bg-destructive/20",
};

const fmt = (us: number) => {
  const ms = us / 1000;
  return ms >= 60_000 ? `${(ms / 60_000).toFixed(1)} min` : ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${Math.round(ms)} ms`;
};

function Tag({ kind, children }: { kind: string; children: React.ReactNode }) {
  return (
    <span className={cn(kind, "w-[3.4rem] shrink-0 rounded bg-kind/15 py-px text-center font-mono text-[9px] font-medium tracking-wider text-kind")}>
      {children}
    </span>
  );
}

/**
 * The run as a waterfall on one time axis: a row per node, and under it a
 * row per model call and tool call. Overlapping bars are branches that ran
 * in parallel. Bar colour is the kind of step; state changes the fill
 * (failed, reused from a checkpoint, skipped, still running).
 */
export const NodeLanes = memo(function NodeLanes({
  states,
  events,
  nodeTypes,
  runStart,
  now,
  selected,
  onSelect,
  onSelectEvent,
}: {
  /** Node type per node id from the run's node records (covers skipped nodes, which emit no typed event). */
  nodeTypes?: ReadonlyMap<string, string>;
  states: NodeStates;
  /** The run's trace events; model and tool call rows are derived from them. */
  events?: readonly TraceEvent[];
  runStart: number | null; // µs
  now: number; // µs, right edge for running nodes
  selected: string | null;
  onSelect: (nodeId: string) => void;
  onSelectEvent?: (e: TraceEvent) => void;
}) {
  const lanes = useMemo(
    () =>
      Object.values(states)
        .filter((s) => s.starts > 0 || s.phase === "skipped" || s.phase === "reused")
        .sort((a, b) => (a.startedAt ?? Infinity) - (b.startedAt ?? Infinity) || a.nodeId.localeCompare(b.nodeId)),
    [states],
  );
  const [showCalls, setShowCalls] = useState<boolean | null>(null);
  const calls = showCalls ?? ((events?.length ?? 0) <= CALLS_DEFAULT_LIMIT);
  // Pairing calls walks the whole trace, so it only runs while call rows are shown
  // (off by default for very large traces, which re-render on every frame while live).
  const spans = useMemo(() => (calls ? buildCallSpans(events ?? []) : NO_SPANS), [calls, events]);
  const hasCalls = calls ? spans.total > 0 : (events?.length ?? 0) > 0;

  if (lanes.length === 0 || runStart === null) return null;
  const end = lanes.reduce((m, l) => Math.max(m, l.endedAt ?? l.startedAt ?? runStart), now);
  const span = Math.max(1, end - runStart);
  const pct = (t: number) => `${(Math.max(0, Math.min(1, (t - runStart) / span)) * 100).toFixed(3)}%`;
  const width = (a: number, b: number) => `calc(${pct(b)} - ${pct(a)})`;
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const track = "relative h-full bg-[linear-gradient(90deg,hsl(var(--border)/0.9)_1px,transparent_1px)] bg-[length:25%_100%]";
  const cols = "grid grid-cols-[minmax(9rem,15rem)_minmax(0,1fr)_4.5rem] items-center gap-3";

  return (
    <Card data-testid="node-lanes" className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <h3 className="text-sm font-medium text-foreground">Node timeline ({lanes.length})</h3>
        {hasCalls && (
          <div className="segmented" role="group" aria-label="Timeline detail">
            <button type="button" aria-pressed={!calls} onClick={() => setShowCalls(false)}>Nodes</button>
            <button type="button" aria-pressed={calls} onClick={() => setShowCalls(true)}>Nodes and calls</button>
          </div>
        )}
      </div>

      {/* time axis */}
      <div className={cn(cols, "border-b border-border bg-surface-sunken/60 px-4 py-1.5")} aria-hidden="true">
        <span className="font-mono text-2xs uppercase tracking-[0.14em] text-subtle">step</span>
        <div className="relative h-4">
          {ticks.map((t) => (
            <span key={t} className={cn("absolute top-0 whitespace-nowrap font-mono text-2xs tabular-nums text-subtle", t === 1 ? "-translate-x-full" : t > 0 && "-translate-x-1/2")} style={{ left: `${t * 100}%` }}>
              {fmt(span * t)}
            </span>
          ))}
        </div>
        <span className="text-right font-mono text-2xs uppercase tracking-[0.14em] text-subtle">time</span>
      </div>

      <div className={cn("flex flex-col py-1", lanes.length > 20 && "max-h-[28rem] overflow-auto")}>
        {lanes.slice(0, MAX_VISIBLE).map((s) => {
          const start = s.startedAt ?? runStart;
          const stop = s.endedAt ?? (s.phase === "running" ? end : start);
          const kind = kindOf(s, nodeTypes?.get(s.nodeId) ?? spans.nodeType.get(s.nodeId));
          const children = calls ? (spans.byNode.get(s.nodeId) ?? []) : [];
          return (
            <div key={s.nodeId} className={`kind-${kind}`}>
              <button
                onClick={() => onSelect(s.nodeId)}
                aria-label={`${s.nodeId}: ${s.phase.replace("_", " ")}${s.latencyMs ? `, ${s.latencyMs} ms` : ""}${s.starts > 1 ? `, started ${s.starts} times` : ""}`}
                aria-pressed={selected === s.nodeId}
                className={cn(cols, "h-8 w-full px-4 text-left text-xs transition-colors duration-fast hover:bg-white/[0.035]", selected === s.nodeId && "bg-white/[0.06]")}
                title={`${s.nodeId}: ${s.phase}${s.starts > 1 ? `, started ${s.starts}×` : ""}${s.latencyMs ? `, ${s.latencyMs} ms` : ""}`}
              >
                <span className="flex min-w-0 items-center gap-2">
                  <Tag kind={`kind-${kind}`}>{KIND_TAG[kind]}</Tag>
                  <span className={cn("truncate font-mono", s.phase === "skipped" ? "text-subtle" : "text-foreground")}>{s.nodeId}</span>
                  {s.starts > 1 && <span className="shrink-0 font-mono text-cyan" title="restarted after recovery">↻{s.starts - 1}</span>}
                  {s.retries > 0 && <span className="shrink-0 font-mono text-warning" title="retries">r{s.retries}</span>}
                </span>
                <span className={track}>
                  <span
                    className={cn("absolute top-1/2 h-3.5 min-w-[3px] -translate-y-1/2 rounded-[4px]", PHASE_BAR[s.phase])}
                    style={{ left: pct(start), width: width(start, stop) }}
                  />
                </span>
                <span className="text-right font-mono text-2xs tabular-nums text-muted-foreground">
                  {s.phase === "skipped" ? "skipped" : s.phase === "reused" ? "reused" : s.latencyMs != null ? fmt(s.latencyMs * 1000) : stop > start ? fmt(stop - start) : "—"}
                </span>
              </button>
              {children.slice(0, MAX_CALLS_PER_NODE).map((c) => {
                const cEnd = c.endUs ?? end;
                const row = (
                  <>
                    <span className="flex min-w-0 items-center gap-2 pl-4">
                      <span aria-hidden="true" className="h-full w-px self-stretch bg-border" />
                      <Tag kind={c.kind === "model" ? "kind-agent" : "kind-tool"}>{c.kind === "model" ? "MODEL" : "TOOL"}</Tag>
                      <span className="truncate font-mono text-muted-foreground">{c.name || "—"}</span>
                    </span>
                    <span className={cn(track, c.kind === "model" ? "kind-agent" : "kind-tool")}>
                      <span className={cn("absolute top-1/2 h-2 min-w-[3px] -translate-y-1/2 rounded-[3px]", SPAN_BAR[c.status])}
                            style={{ left: pct(c.startUs), width: width(c.startUs, cEnd) }} />
                    </span>
                    <span className="text-right font-mono text-2xs tabular-nums text-subtle">
                      {c.status === "reused" ? "receipt" : c.status === "rejected" ? "rejected" : c.status === "running" ? "…" : fmt(cEnd - c.startUs)}
                    </span>
                  </>
                );
                const cls = cn(cols, "h-6 w-full px-4 text-left text-xs");
                const label = `${c.kind === "model" ? "model call" : "tool call"} ${c.name}: ${c.status}`;
                return onSelectEvent ? (
                  <button key={c.id} type="button" onClick={() => onSelectEvent(c.event)} aria-label={`Open ${label}`} title={label}
                          className={cn(cls, "transition-colors duration-fast hover:bg-white/[0.035]")}>{row}</button>
                ) : <div key={c.id} className={cls} title={label}>{row}</div>;
              })}
              {children.length > MAX_CALLS_PER_NODE && (
                <p className="px-4 py-1 pl-12 text-2xs text-subtle">+ {children.length - MAX_CALLS_PER_NODE} more calls in this step (see Models and tools)</p>
              )}
            </div>
          );
        })}
        {lanes.length > MAX_VISIBLE && (
          <span className="px-4 py-1 text-xs text-muted-foreground">
            {lanes.length - MAX_VISIBLE} more nodes not drawn; select them from the trace.
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border px-4 py-2.5 text-2xs text-subtle">
        {(["completed", "running", "failed", "reused", "skipped", "needs_reconciliation"] as NodePhase[]).map((p) => (
          <span key={p} className="kind-agent flex items-center gap-1.5">
            <span className={cn("inline-block h-2 w-4 rounded-[3px]", PHASE_BAR[p].replace("motion-safe:animate-pulse", ""))} />
            {p.replace("_", " ")}
          </span>
        ))}
        <span>bar colour = kind of step · ↻ restarted after recovery · r retries</span>
      </div>
    </Card>
  );
});
