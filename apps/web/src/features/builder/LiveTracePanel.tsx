import { ExternalLink, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ExecutionSummary } from "@/lib/runTrace";
import { agentSummary } from "@/lib/traceSummary";
import { cn } from "@/lib/utils";
import type { StreamState } from "@/lib/ws";
import type { TraceEvent } from "@/types";

import { eventBadgeVariant } from "../runs/eventStyle";
import { StreamStatus } from "../runs/StreamStatus";
import { formatCost, eventCostKind } from "@/lib/format";

interface LiveTracePanelProps {
  runId: string;
  runStatus: string;
  /** The newest events (bounded); the run page has the full trace. */
  events: TraceEvent[];
  totalEvents: number;
  summary: ExecutionSummary;
  stream: StreamState | null;
  streamDetail?: string;
  onRetry: () => void;
  onClose: () => void;
}

export function LiveTracePanel({
  runId,
  runStatus,
  events,
  totalEvents,
  summary,
  stream,
  streamDetail,
  onRetry,
  onClose,
}: LiveTracePanelProps) {
  const running = summary.nodes.running;
  // Follow the newest event while the reader is at the bottom; scrolling up to
  // read earlier events stops following until they scroll back down.
  const listRef = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  useEffect(() => {
    const el = listRef.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [events.length]);
  return (
    <div className="flex h-56 shrink-0 flex-col rounded-lg border border-border bg-card">
      <div className="flex items-center justify-between border-b border-border px-4 py-2">
        <div className="flex items-center gap-3 text-sm">
          <span className="font-medium">Live run</span>
          <code className="text-xs text-muted-foreground">{runId}</code>
          <Badge
            variant={
              runStatus === "completed"
                ? "success"
                : runStatus === "failed" || runStatus.startsWith("rejected")
                  ? "destructive"
                  : runStatus === "cancelled"
                    ? "muted"
                    : "default"
            }
          >
            {runStatus}
          </Badge>
          <StreamStatus state={stream} detail={streamDetail} onRetry={onRetry} />
          {running > 1 && <span className="text-xs text-accent-foreground">{running} branches running</span>}
          <span className="hidden text-xs text-muted-foreground md:inline">
            {[
              summary.peakParallel > 1 && `peak ${summary.peakParallel} parallel`,
              summary.modelCalls && `${summary.modelCalls} model calls`,
              summary.toolCalls && `${summary.toolCalls} tool calls`,
              summary.retries && `${summary.retries} retries`,
              summary.recoveries && `${summary.recoveries} recoveries`,
              summary.nodes.skipped && `${summary.nodes.skipped} skipped`,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <Link
            to={`/runs/${runId}`}
            className="flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs hover:bg-secondary"
          >
            <ExternalLink className="h-3.5 w-3.5" /> Open run details
          </Link>
          <Button size="icon" variant="ghost" onClick={onClose} title="Close">
            <X className="h-4 w-4" />
          </Button>
        </div>
      </div>

      <div
        ref={listRef}
        data-testid="live-trace-list"
        onScroll={(e) => {
          const el = e.currentTarget;
          following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
        className="flex-1 overflow-auto p-3 font-mono text-xs"
      >
        {events.length === 0 ? (
          <span className="text-muted-foreground">Waiting for events…</span>
        ) : (
          <>
          {totalEvents > events.length && (
            <div className="mb-1 text-muted-foreground">
              Showing the newest {events.length} of {totalEvents} events; the run page has all of them.
            </div>
          )}
          <ul className="flex flex-col gap-1">
            {events.map((e) => (
              <li key={e.event_id} className="flex items-center gap-2">
                <Badge variant={eventBadgeVariant(e.event_type)}>{e.event_type}</Badge>
                {e.node_id && <span className="text-muted-foreground">{e.node_id}</span>}
                {e.model_name && <span className="text-violet-400">{e.model_name}</span>}
                {e.tool_name && <span className="text-amber-400">{e.tool_name}</span>}
                {agentSummary(e) && <span className="text-sky-400">{agentSummary(e)}</span>}
                {typeof e.metadata_json?.attempt === "number" && (
                  <span className="text-muted-foreground">
                    attempt {e.metadata_json.attempt}
                  </span>
                )}
                <span
                  className={cn(
                    e.status === "success" && "text-success",
                    e.status === "failed" && "text-destructive",
                  )}
                >
                  {e.status}
                </span>
                {e.input_tokens + e.output_tokens > 0 && (
                  <span className="text-muted-foreground">
                    {e.input_tokens}/{e.output_tokens} tok
                  </span>
                )}
                {e.estimated_cost_usd > 0 && (
                  <span className="text-muted-foreground">
                    {formatCost(e.estimated_cost_usd, eventCostKind(e))}
                  </span>
                )}
                {e.latency_ms > 0 && (
                  <span className="text-muted-foreground">{e.latency_ms}ms</span>
                )}
                {e.error_message && (
                  <span className="text-destructive">{e.error_message}</span>
                )}
                <span className="ml-auto text-muted-foreground">
                  {new Date(e.timestamp).toLocaleTimeString()}
                </span>
              </li>
            ))}
          </ul>
          </>
        )}
      </div>
    </div>
  );
}
