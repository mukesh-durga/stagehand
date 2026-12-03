import { ExternalLink, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { ExecutionSummary } from "@/lib/runTrace";
import type { StreamState } from "@/lib/ws";
import type { TraceEvent } from "@/types";

import { EventLine } from "../runs/EventLine";
import { StreamStatus } from "../runs/StreamStatus";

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
    <div className="panel flex h-56 shrink-0 animate-fade-up flex-col">
      <div className="flex items-center justify-between border-b border-border px-4 py-2">
        <div className="flex items-center gap-3 text-sm">
          <span className="index-label"><b>Live run</b></span>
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
          <ul className="flex flex-col">
            {events.map((e) => (
              <li key={e.event_id} className="flex animate-event-in items-center gap-2.5 rounded-md px-1 py-[3px]">
                <EventLine e={e} showStatus />
                <span className="ml-auto shrink-0 pl-2 text-subtle">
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
