import { ChevronLeft, ChevronRight } from "lucide-react";
import { memo, useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { timestampMicros } from "@/lib/runTrace";
import { cn } from "@/lib/utils";
import type { TraceEvent } from "@/types";

import { EventLine } from "./EventLine";
import { EVENT_GROUPS } from "./eventStyle";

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

  const originUs = events.length ? timestampMicros(events[0].timestamp) : undefined;

  return (
    <Card className="min-w-0 flex-1 overflow-hidden" data-testid="trace-timeline">
      <div className="flex flex-col gap-2 border-b border-border px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-foreground">
            Trace timeline ({filtered.length === events.length ? events.length : `${filtered.length} of ${events.length}`})
          </h3>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="segmented" role="group" aria-label="Event filter">
              {Object.keys(EVENT_GROUPS).map((g) => (
                <button key={g} type="button" aria-pressed={group === g} onClick={() => setGroup(g)}>
                  {g}
                </button>
              ))}
            </div>
            {nodeFilter && (
              <button
                onClick={onClearNodeFilter}
                className="rounded-md border border-violet/40 bg-violet/10 px-2 py-1 text-xs text-accent-foreground transition-colors hover:bg-violet/20"
                title="Clear node filter"
              >
                node: {nodeFilter} ×
              </button>
            )}
          </div>
        </div>
        {header}
      </div>
      <div className="p-2">
        {rows.length === 0 ? (
          <span className="block px-2 py-3 text-sm text-muted-foreground">No trace events{group !== "all" || nodeFilter ? " match" : ""}.</span>
        ) : (
          <ul className="flex flex-col font-mono text-xs">
            {rows.map((e) => (
              // Live: rows mount as events arrive over the WebSocket and slide in (CSS only; reduced motion disables it).
              <li key={e.event_id} className={live ? "animate-event-in" : undefined}>
                <button
                  onClick={() => onSelect(e)}
                  className={cn(
                    "flex w-full items-center gap-2.5 rounded-md px-2 py-[5px] text-left transition-colors duration-fast hover:bg-white/[0.04]",
                    selected?.event_id === e.event_id && "bg-white/[0.06] ring-1 ring-inset ring-violet/35",
                  )}
                >
                  <EventLine e={e} originUs={originUs} />
                  <span className="ml-auto shrink-0 pl-2 text-subtle">
                    {new Date(e.timestamp).toLocaleTimeString()}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
        {pages > 1 && (
          <div className="mt-2 flex items-center gap-2 border-t border-border px-2 pt-2 text-xs text-muted-foreground">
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
      </div>
    </Card>
  );
});
