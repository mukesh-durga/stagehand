import { ChevronLeft, ChevronRight } from "lucide-react";
import { memo, useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { agentSummary } from "@/lib/traceSummary";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

import { EVENT_GROUPS, eventBadgeVariant } from "./eventStyle";
import { formatCost, eventCostKind } from "@/lib/format";

/** Rows rendered at once. Long traces page instead of rendering every row. */
export const TIMELINE_PAGE = 200;

/**
 * The full ordered trace with filters and paging. While a run is live and the
 * viewer is on the last page, the page follows new events.
 */
export const TraceTimeline = memo(function TraceTimeline({
  events,
  nodeFilter,
  onClearNodeFilter,
  selected,
  onSelect,
  header,
  live = false,
}: {
  live?: boolean;
  events: TraceEvent[];
  nodeFilter: string | null;
  onClearNodeFilter: () => void;
  selected: TraceEvent | null;
  onSelect: (e: TraceEvent) => void;
  header?: React.ReactNode;
}) {
  const [group, setGroup] = useState("all");
  const [page, setPage] = useState(0);
  // Live: follow the newest page. Finished: start at the beginning.
  const [follow, setFollow] = useState(live);

  const filtered = useMemo(() => {
    const keep = EVENT_GROUPS[group] ?? EVENT_GROUPS.all;
    if (group === "all" && !nodeFilter) return events;
    return events.filter((e) => keep(e.event_type) && (!nodeFilter || e.node_id === nodeFilter));
  }, [events, group, nodeFilter]);

  const pages = Math.max(1, Math.ceil(filtered.length / TIMELINE_PAGE));
  useEffect(() => setPage(0), [group, nodeFilter]);
  useEffect(() => {
    if (follow) setPage(pages - 1);
  }, [follow, pages]);
  const current = Math.min(page, pages - 1);
  const rows = filtered.slice(current * TIMELINE_PAGE, (current + 1) * TIMELINE_PAGE);
  const go = (p: number) => {
    setPage(p);
    setFollow(p === pages - 1);
  };

  return (
    <Card className="min-w-0 flex-1" data-testid="trace-timeline">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>
            Trace timeline ({filtered.length === events.length ? events.length : `${filtered.length} of ${events.length}`})
          </CardTitle>
          <div className="flex flex-wrap items-center gap-1 text-xs">
            {Object.keys(EVENT_GROUPS).map((g) => (
              <button
                key={g}
                onClick={() => setGroup(g)}
                className={cn(
                  "rounded-md border border-border px-2 py-0.5",
                  group === g ? "bg-secondary text-foreground" : "text-muted-foreground hover:bg-secondary",
                )}
              >
                {g}
              </button>
            ))}
            {nodeFilter && (
              <button
                onClick={onClearNodeFilter}
                className="rounded-md border border-violet/40 px-2 py-0.5 text-accent-foreground"
                title="Clear node filter"
              >
                node: {nodeFilter} ×
              </button>
            )}
          </div>
        </div>
        {header}
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <span className="text-sm text-muted-foreground">No trace events{group !== "all" || nodeFilter ? " match" : ""}.</span>
        ) : (
          <ul className="flex flex-col gap-1 font-mono text-xs">
            {rows.map((e) => {
              const summary = agentSummary(e);
              return (
                // Live: rows mount as events arrive over the WebSocket and slide in (CSS only; reduced motion disables it).
                <li key={e.event_id} className={live ? "animate-event-in" : undefined}>
                  <button
                    onClick={() => onSelect(e)}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md px-2 py-1 text-left transition-colors duration-fast hover:bg-surface-raised",
                      selected?.event_id === e.event_id && "bg-surface-raised ring-1 ring-inset ring-violet/30",
                    )}
                  >
                    <Badge variant={eventBadgeVariant(e.event_type)}>{e.event_type}</Badge>
                    {e.node_id && <span className="text-muted-foreground">{e.node_id}</span>}
                    {e.model_name && <span className="text-accent-foreground">{e.model_name}</span>}
                    {e.tool_name && <span className="text-amber-300">{e.tool_name}</span>}
                    {summary && <span className="text-cyan">{summary}</span>}
                    {e.input_tokens + e.output_tokens > 0 && (
                      <span className="text-muted-foreground">
                        {e.input_tokens}/{e.output_tokens} tok
                      </span>
                    )}
                    {e.estimated_cost_usd > 0 && (
                      <span className="text-muted-foreground">{formatCost(e.estimated_cost_usd, eventCostKind(e))}</span>
                    )}
                    {e.latency_ms > 0 && <span className="text-muted-foreground">{e.latency_ms}ms</span>}
                    {e.error_message && <span className="truncate text-destructive">{e.error_message}</span>}
                    <span className="ml-auto shrink-0 text-muted-foreground">
                      {new Date(e.timestamp).toLocaleTimeString()}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        {pages > 1 && (
          <div className="mt-3 flex items-center gap-2 text-xs text-muted-foreground">
            <Button size="sm" variant="outline" disabled={current === 0} onClick={() => go(current - 1)}>
              <ChevronLeft className="h-3.5 w-3.5" />
            </Button>
            <span>
              page {current + 1} of {pages} · events {current * TIMELINE_PAGE + 1}–
              {Math.min(filtered.length, (current + 1) * TIMELINE_PAGE)}
            </span>
            <Button size="sm" variant="outline" disabled={current >= pages - 1} onClick={() => go(current + 1)}>
              <ChevronRight className="h-3.5 w-3.5" />
            </Button>
            <Button size="sm" variant="ghost" onClick={() => go(0)} disabled={current === 0}>
              first
            </Button>
            <Button size="sm" variant="ghost" onClick={() => go(pages - 1)} disabled={current === pages - 1}>
              latest
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
});
