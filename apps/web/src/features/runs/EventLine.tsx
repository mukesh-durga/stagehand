import { ArrowDownLeft, ArrowUpRight } from "lucide-react";

import { formatCost, eventCostKind } from "@/lib/format";
import { timestampMicros } from "@/lib/runTrace";
import { agentSummary } from "@/lib/traceSummary";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

import { eventKind } from "./eventStyle";

const offset = (us: number) => {
  const ms = us / 1000;
  return ms >= 60_000 ? `+${(ms / 60_000).toFixed(1)}m` : ms >= 1000 ? `+${(ms / 1000).toFixed(2)}s` : `+${Math.round(ms)}ms`;
};

/**
 * One trace event on one line, the same in the debugger timeline and the
 * builder's live panel: time since the run started, a tag for the kind of
 * event (with an arrow for requests and responses), the event type, then
 * what it carried.
 */
export function EventLine({ e, originUs, showStatus = false }: { e: TraceEvent; originUs?: number; showStatus?: boolean }) {
  const kind = eventKind(e.event_type);
  const summary = agentSummary(e);
  const tokens = e.input_tokens + e.output_tokens;
  return (
    <>
      {originUs !== undefined && (
        <span className="w-[4.25rem] shrink-0 text-right tabular-nums text-subtle">{offset(Math.max(0, timestampMicros(e.timestamp) - originUs))}</span>
      )}
      <span className={cn(kind.cls, "inline-flex w-[4.4rem] shrink-0 items-center justify-center gap-0.5 rounded bg-kind/15 py-px text-[9.5px] font-medium tracking-wider text-kind")}>
        {kind.dir === "out" && <ArrowUpRight className="size-2.5" aria-label="request" />}
        {kind.dir === "in" && <ArrowDownLeft className="size-2.5" aria-label="response" />}
        {kind.tag}
      </span>
      <span className="shrink-0 text-foreground">{e.event_type}</span>
      {e.node_id && <span className="shrink-0 text-muted-foreground">{e.node_id}</span>}
      {e.model_name && <span className="kind-agent shrink-0 text-kind">{e.model_name}</span>}
      {e.tool_name && <span className="kind-tool shrink-0 text-kind">{e.tool_name}</span>}
      {summary && <span className="truncate text-cyan">{summary}</span>}
      {typeof e.metadata_json?.attempt === "number" && <span className="shrink-0 text-subtle">attempt {e.metadata_json.attempt}</span>}
      {showStatus && e.status && (
        <span className={cn("shrink-0", e.status === "success" ? "text-success" : e.status === "failed" ? "text-destructive" : "text-subtle")}>{e.status}</span>
      )}
      {tokens > 0 && <span className="shrink-0 text-muted-foreground">{e.input_tokens}/{e.output_tokens} tok</span>}
      {e.estimated_cost_usd > 0 && <span className="shrink-0 text-muted-foreground">{formatCost(e.estimated_cost_usd, eventCostKind(e))}</span>}
      {e.latency_ms > 0 && <span className="shrink-0 text-muted-foreground">{e.latency_ms}ms</span>}
      {e.error_message && <span className="truncate text-destructive">{e.error_message}</span>}
    </>
  );
}
