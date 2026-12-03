import { StatusGlyph, toExecState } from "@/components/ui/status";
import { AlertCircle, ChevronRight, History, Loader2, RefreshCw, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, listRuns, listWorkflows } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { WorkflowRun } from "@/types";

import { RunStatusBadge } from "./RunStatusBadge";

type Filter = "all" | "active" | "completed" | "failed" | "cancelled";

const FILTERS: { id: Filter; label: string; match: (r: WorkflowRun) => boolean }[] = [
  { id: "all", label: "All", match: () => true },
  { id: "active", label: "Active", match: (r) => r.status === "queued" || r.status === "running" },
  { id: "completed", label: "Completed", match: (r) => r.status === "completed" },
  { id: "failed", label: "Failed", match: (r) => r.status === "failed" || r.status === "needs_reconciliation" },
  { id: "cancelled", label: "Cancelled", match: (r) => r.status === "cancelled" },
];

/** Plain-language reason a run ended, when it did not simply complete. */
const REASONS: Record<string, string> = {
  budget_exceeded: "budget reached",
  max_runtime_exceeded: "runtime limit",
  quota_exceeded: "daily quota reached",
  max_steps_exceeded: "step limit",
  agent_limit: "agent iteration limit",
  node_failed: "node failed",
  cancelled: "cancelled by user",
  needs_reconciliation: "side effect needs review",
};

function duration(ms: number | null): string {
  if (ms == null) return "—";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}

function when(iso: string): string {
  const d = new Date(iso);
  const mins = Math.round((Date.now() - d.getTime()) / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  if (mins < 24 * 60) return `${Math.round(mins / 60)} h ago`;
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function RunsListPage() {
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [filter, setFilter] = useState<Filter>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [r, w] = await Promise.all([listRuns(), listWorkflows().catch(() => [])]);
      setRuns(r);
      setNames(Object.fromEntries(w.map((wf) => [wf.id, wf.name])));
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 0
          ? "Cannot reach the backend API."
          : "Failed to load runs.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const counts = useMemo(
    () => Object.fromEntries(FILTERS.map((f) => [f.id, runs.filter(f.match).length])) as Record<Filter, number>,
    [runs],
  );
  const shown = runs.filter(FILTERS.find((f) => f.id === filter)!.match);

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>Observe</b><span aria-hidden="true">/</span>Runs</span>
          <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Runs</h1>
          <p className="text-sm text-muted-foreground">
            Every execution of your workflows, newest first. Open one to debug it.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh
        </Button>
      </div>

      {runs.length > 0 && (
        <div role="group" aria-label="Filter runs by status" className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              aria-pressed={filter === f.id}
              onClick={() => setFilter(f.id)}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs transition-colors",
                filter === f.id
                  ? "border-primary/50 bg-primary/15 text-foreground"
                  : "border-border text-muted-foreground hover:border-border-strong hover:text-foreground",
              )}
            >
              {f.label}
              <span className="font-mono tabular-nums text-subtle">{counts[f.id]}</span>
            </button>
          ))}
        </div>
      )}

      {error && (
        <div role="alert" className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" />
          {error}
        </div>
      )}

      {loading && runs.length === 0 ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading runs…
        </div>
      ) : runs.length === 0 && !error ? (
        <Card>
          <CardHeader>
            <CardTitle>No runs yet</CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted-foreground">
            Run a workflow from the builder to see it here.
          </CardContent>
        </Card>
      ) : (
        <Card className="overflow-hidden p-0">
          <div className="hidden grid-cols-[minmax(0,1fr)_8.5rem_5.5rem_6rem_6rem_1rem] gap-4 border-b border-border px-4 py-2 font-mono text-2xs uppercase tracking-wider text-subtle md:grid">
            <span>Workflow · run</span>
            <span>Status</span>
            <span className="text-right">Duration</span>
            <span className="text-right">Tokens</span>
            <span className="text-right">Started</span>
            <span />
          </div>
          <ul className="divide-y divide-border">
            {shown.map((run) => {
              const reason = run.status !== "completed" && run.termination_reason
                ? REASONS[run.termination_reason] ?? run.termination_reason.replace(/_/g, " ")
                : null;
              const tokens = (run.total_input_tokens ?? 0) + (run.total_output_tokens ?? 0);
              return (
                <li key={run.id}>
                  <Link
                    to={`/runs/${run.id}`}
                    title={run.id}
                    className="group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-2.5 transition-colors hover:bg-white/[0.035] focus-visible:bg-white/[0.05] focus-visible:outline-none md:grid-cols-[minmax(0,1fr)_8.5rem_5.5rem_6rem_6rem_1rem]"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <StatusGlyph state={run.status === "completed" && run.recovered ? "recovered" : toExecState(run.status)} />
                      <div className="min-w-0">
                      <div className="flex min-w-0 items-center gap-2">
                        <span className="truncate text-sm font-medium">
                          {names[run.workflow_id] ?? "Workflow"}
                        </span>
                        {run.replay_of_run_id && (
                          <Badge variant="cyan" className="shrink-0"><RotateCcw className="h-3 w-3" />replay</Badge>
                        )}
                        {run.recovered && (
                          <Badge variant="violet" className="shrink-0"><History className="h-3 w-3" />recovered</Badge>
                        )}
                      </div>
                      <div className="mt-0.5 flex min-w-0 items-center gap-2 font-mono text-2xs text-subtle">
                        <span>{run.id.slice(0, 8)}</span>
                        {reason && <span className="truncate text-muted-foreground">· {reason}</span>}
                      </div>
                      </div>
                    </div>
                    <div className="justify-self-end md:justify-self-start"><RunStatusBadge status={run.status} /></div>
                    <span className="col-span-2 font-mono text-2xs text-subtle md:hidden">
                      {duration(run.total_latency_ms)} · {tokens.toLocaleString()} tokens · {when(run.created_at)}
                    </span>
                    <span className="hidden text-right font-mono text-xs tabular-nums text-muted-foreground md:block">
                      {duration(run.total_latency_ms)}
                    </span>
                    <span className="hidden text-right font-mono text-xs tabular-nums text-muted-foreground md:block">
                      {tokens ? tokens.toLocaleString() : "—"}
                    </span>
                    <time
                      dateTime={run.created_at}
                      title={new Date(run.created_at).toLocaleString()}
                      className="hidden text-right text-xs text-muted-foreground md:block"
                    >
                      {when(run.created_at)}
                    </time>
                    <ChevronRight className="hidden h-4 w-4 text-subtle transition-transform group-hover:translate-x-0.5 md:block" />
                  </Link>
                </li>
              );
            })}
            {shown.length === 0 && (
              <li className="px-4 py-6 text-center text-sm text-muted-foreground">No runs match this filter.</li>
            )}
          </ul>
        </Card>
      )}
    </div>
  );
}
