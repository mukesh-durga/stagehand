import { memo, useMemo } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { NodePhase, NodeStates } from "@/lib/runTrace";
import { cn } from "@/lib/utils";

const BAR: Record<NodePhase, string> = {
  running: "bg-primary/60 animate-pulse",
  completed: "bg-success/70",
  reused: "bg-success/30",
  failed: "bg-destructive/70",
  cancelled: "bg-muted-foreground/40",
  skipped: "bg-transparent border border-dashed border-muted-foreground/40",
  needs_reconciliation: "bg-amber-500/70",
};

/** Above this many nodes, lanes render in a scroll box (the DOM stays small). */
const MAX_VISIBLE = 400;

/**
 * One lane per node on a shared time axis: overlapping bars are branches that
 * ran in parallel; retries/restarts and reuse are marked on the lane.
 */
export const NodeLanes = memo(function NodeLanes({
  states,
  runStart,
  now,
  selected,
  onSelect,
}: {
  states: NodeStates;
  runStart: number | null; // µs
  now: number; // µs, right edge for running nodes
  selected: string | null;
  onSelect: (nodeId: string) => void;
}) {
  const lanes = useMemo(
    () =>
      Object.values(states)
        .filter((s) => s.starts > 0 || s.phase === "skipped" || s.phase === "reused")
        .sort((a, b) => (a.startedAt ?? Infinity) - (b.startedAt ?? Infinity) || a.nodeId.localeCompare(b.nodeId)),
    [states],
  );
  if (lanes.length === 0 || runStart === null) return null;
  const end = lanes.reduce((m, l) => Math.max(m, l.endedAt ?? l.startedAt ?? runStart), now);
  const span = Math.max(1, end - runStart);
  const pct = (t: number) => `${(((t - runStart) / span) * 100).toFixed(3)}%`;
  return (
    <Card data-testid="node-lanes">
      <CardHeader>
        <CardTitle>Node timeline ({lanes.length})</CardTitle>
      </CardHeader>
      <CardContent>
        <div className={cn("flex flex-col gap-1", lanes.length > 20 && "max-h-96 overflow-auto pr-1")}>
          {lanes.slice(0, MAX_VISIBLE).map((s) => {
            const start = s.startedAt ?? runStart;
            const stop = s.endedAt ?? (s.phase === "running" ? end : start);
            return (
              <button
                key={s.nodeId}
                onClick={() => onSelect(s.nodeId)}
                className={cn(
                  "grid grid-cols-[10rem_1fr] items-center gap-2 rounded px-1 text-left text-xs hover:bg-secondary",
                  selected === s.nodeId && "bg-secondary",
                )}
                title={`${s.nodeId}: ${s.phase}${s.starts > 1 ? `, started ${s.starts}×` : ""}${s.latencyMs ? `, ${s.latencyMs} ms` : ""}`}
              >
                <span className="truncate font-mono">
                  {s.nodeId}
                  {s.starts > 1 && <span className="ml-1 text-amber-500">↻{s.starts - 1}</span>}
                  {s.retries > 0 && <span className="ml-1 text-muted-foreground">r{s.retries}</span>}
                </span>
                <span className="relative h-3 rounded bg-secondary/40">
                  <span
                    className={cn("absolute top-0 h-3 min-w-[3px] rounded", BAR[s.phase])}
                    style={{ left: pct(start), width: `calc(${pct(stop)} - ${pct(start)})` }}
                  />
                </span>
              </button>
            );
          })}
          {lanes.length > MAX_VISIBLE && (
            <span className="text-xs text-muted-foreground">
              {lanes.length - MAX_VISIBLE} more nodes not drawn; select them from the trace.
            </span>
          )}
        </div>
        <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-muted-foreground">
          {(["completed", "running", "failed", "reused", "skipped", "needs_reconciliation"] as NodePhase[]).map((p) => (
            <span key={p} className="flex items-center gap-1">
              <span className={cn("inline-block h-2 w-3 rounded", BAR[p].replace("animate-pulse", ""))} />
              {p.replace("_", " ")}
            </span>
          ))}
          <span>↻ restarted after recovery · r retries</span>
        </div>
      </CardContent>
    </Card>
  );
});
