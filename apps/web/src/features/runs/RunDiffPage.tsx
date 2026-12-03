import { AlertCircle, AlertTriangle, ArrowLeft, Loader2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { ApiError, diffRuns } from "@/lib/api";
import type { RunDiffResponse } from "@/types";

import { RunStatusBadge } from "./RunStatusBadge";
import { usd } from "@/lib/format";

/**
 * One compared measure. `better` says which direction is an improvement
 * (lower latency, cost, retries); B is compared with A.
 */
function ChangeCard({
  title,
  value,
  changed,
  better,
}: {
  title: string;
  value: React.ReactNode;
  changed: boolean;
  better?: boolean | null;
}) {
  return (
    <Card className={cn("p-4 transition-colors", changed && "border-violet/50")}>
      <span className="eyebrow">{title}</span>
      <div className="mt-1.5 flex items-baseline gap-1.5">
        <span className={cn(
          "font-mono text-lg font-medium tabular-nums",
          !changed ? "text-subtle" : better === true ? "text-success" : better === false ? "text-warning" : "text-foreground",
        )}>
          {value}
        </span>
        {changed && better != null && (
          <span className={cn("text-2xs", better ? "text-success" : "text-warning")}>{better ? "▼ better" : "▲ worse"}</span>
        )}
      </div>
    </Card>
  );
}

const delta = (n: number) => (n > 0 ? `+${n}` : `${n}`);
const yesNo = (b: boolean) => (b ? "changed" : "same");

/** Cost difference between runs: "$0" when equal (e.g. both local). */
const signedUsd = (v: number) => (v < 0 ? `−${usd(-v)}` : v > 0 ? `+${usd(v)}` : "$0");

export function RunDiffPage() {
  const { runId, otherRunId } = useParams<{ runId: string; otherRunId: string }>();
  const navigate = useNavigate();

  const [diff, setDiff] = useState<RunDiffResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const load = useCallback(async () => {
    if (!runId || !otherRunId) return;
    setLoading(true);
    setError(null);
    setNotFound(false);
    try {
      setDiff(await diffRuns(runId, otherRunId));
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setNotFound(true);
      else setError("Failed to load diff.");
    } finally {
      setLoading(false);
    }
  }, [runId, otherRunId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading diff…
      </div>
    );
  }

  if (notFound) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
        <AlertCircle className="h-4 w-4" /> One or both runs were not found.
      </div>
    );
  }

  if (error || !diff) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
        <AlertCircle className="h-4 w-4" />
        {error ?? "Failed to load diff."}
        <Button size="sm" variant="outline" className="ml-3" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  const { run_a, run_b, summary, node_diffs, event_diffs, output_diff } = diff;
  const anyDiff =
    summary.status_changed ||
    summary.latency_delta_ms !== 0 ||
    summary.input_tokens_delta !== 0 ||
    summary.output_tokens_delta !== 0 ||
    summary.cost_delta !== 0 ||
    summary.error_changed ||
    summary.model_changed ||
    summary.tool_changed ||
    summary.retry_count_delta !== 0 ||
    summary.fallback_changed ||
    output_diff.changed;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      {/* Header */}
      <div className="flex items-center gap-3">
        <Button size="icon" variant="ghost" onClick={() => navigate(`/runs/${runId}`)} title="Back">
          <ArrowLeft className="h-4 w-4" />
        </Button>
        <div className="flex flex-1 flex-wrap items-center gap-x-6 gap-y-2 text-sm">
          <div className="flex flex-col items-start gap-1">
            <div className="index-label"><b className="!text-muted-foreground">Run A</b><span aria-hidden="true">/</span>baseline</div>
            <span className="flex items-center gap-2">
              <button onClick={() => navigate(`/runs/${run_a.id}`)} className="font-mono hover:underline">
                {run_a.id.slice(0, 8)}…
              </button>
              <RunStatusBadge status={run_a.status} />
            </span>
          </div>
          <span className="rounded-full border border-border bg-surface px-2 py-0.5 font-mono text-2xs text-subtle">vs</span>
          <div className="flex flex-col items-start gap-1">
            <div className="index-label"><b>Run B</b><span aria-hidden="true">/</span>compared</div>
            <span className="flex items-center gap-2">
              <button onClick={() => navigate(`/runs/${run_b.id}`)} className="font-mono hover:underline">
                {run_b.id.slice(0, 8)}…
              </button>
              <RunStatusBadge status={run_b.status} />
            </span>
          </div>
        </div>
      </div>

      {summary.workflow_version_changed && (
        <div className="flex items-center gap-2 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm text-warning">
          <AlertTriangle className="h-4 w-4" /> These runs used different workflow versions.
        </div>
      )}

      {!anyDiff && (
        <div className="rounded-md border border-success/40 bg-success/10 px-3 py-2 text-sm text-success">
          No differences detected between these runs.
        </div>
      )}

      {/* Summary cards */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 2xl:grid-cols-7">
        <ChangeCard title="Status" value={yesNo(summary.status_changed)} changed={summary.status_changed} />
        <ChangeCard
          title="Latency Δ"
          value={`${delta(summary.latency_delta_ms)} ms`}
          changed={summary.latency_delta_ms !== 0}
          better={summary.latency_delta_ms < 0}
        />
        <ChangeCard
          title="Output tok Δ"
          value={delta(summary.output_tokens_delta)}
          changed={summary.output_tokens_delta !== 0}
        />
        <ChangeCard
          title="Cost Δ"
          value={signedUsd(summary.cost_delta)}
          changed={summary.cost_delta !== 0}
          better={summary.cost_delta < 0}
        />
        <ChangeCard title="Retries Δ" value={delta(summary.retry_count_delta)} changed={summary.retry_count_delta !== 0} better={summary.retry_count_delta < 0} />
        <ChangeCard title="Fallback" value={yesNo(summary.fallback_changed)} changed={summary.fallback_changed} />
        <ChangeCard title="Model/Tool" value={yesNo(summary.model_changed || summary.tool_changed)} changed={summary.model_changed || summary.tool_changed} />
      </div>

      {/* Latency by node: A against B on one scale */}
      {node_diffs.some((n) => n.latency_a_ms > 0 || n.latency_b_ms > 0) && (
        <Card>
          <CardHeader className="flex-row items-start justify-between gap-3 space-y-0">
            <div className="flex flex-col gap-1">
              <CardTitle>Latency by node</CardTitle>
              <p className="text-xs text-subtle">Both runs on one scale. The step that moved the total is the one whose bars differ.</p>
            </div>
            <ul className="flex shrink-0 items-center gap-4 text-xs text-muted-foreground">
              <li className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-muted-foreground/60" />Run A</li>
              <li className="flex items-center gap-1.5"><span className="h-2 w-3 rounded-sm bg-violet" />Run B</li>
            </ul>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {(() => {
              const max = Math.max(1, ...node_diffs.flatMap((n) => [n.latency_a_ms, n.latency_b_ms]));
              return node_diffs.map((n) => (
                <div key={n.node_id} className="grid grid-cols-[minmax(5rem,10rem)_1fr_5.5rem] items-center gap-3 text-xs">
                  <span className="truncate font-mono text-foreground">{n.node_id}</span>
                  <div className="flex flex-col gap-[3px]" role="img" aria-label={`${n.node_id}: run A ${n.latency_a_ms} ms, run B ${n.latency_b_ms} ms`}>
                    <div className="h-2 overflow-hidden rounded-full bg-surface-overlay/60">
                      <div className="h-full origin-left animate-bar-grow rounded-full bg-muted-foreground/60" style={{ width: `${(n.latency_a_ms / max) * 100}%`, minWidth: n.latency_a_ms > 0 ? 3 : 0 }} />
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-surface-overlay/60">
                      <div className="h-full origin-left animate-bar-grow rounded-full bg-violet" style={{ width: `${(n.latency_b_ms / max) * 100}%`, minWidth: n.latency_b_ms > 0 ? 3 : 0 }} />
                    </div>
                  </div>
                  <span className={cn("text-right font-mono tabular-nums", n.latency_delta_ms === 0 ? "text-subtle" : n.latency_delta_ms < 0 ? "text-success" : "text-warning")}>
                    {delta(n.latency_delta_ms)} ms
                  </span>
                </div>
              ));
            })()}
          </CardContent>
        </Card>
      )}

      {/* Node diff table */}
      <Card>
        <CardHeader>
          <CardTitle>Node comparison ({node_diffs.length})</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto" tabIndex={0}>
          <table className="w-full text-left text-xs">
            <thead className="text-muted-foreground">
              <tr className="border-b border-border">
                <th className="py-1 pr-3">node</th>
                <th className="py-1 pr-3">status A/B</th>
                <th className="py-1 pr-3">model A/B</th>
                <th className="py-1 pr-3">tool A/B</th>
                <th className="py-1 pr-3">latency Δ</th>
                <th className="py-1 pr-3">out tok A/B</th>
                <th className="py-1 pr-3">cost Δ</th>
                <th className="py-1 pr-3">retries A/B</th>
                <th className="py-1 pr-3">fallback</th>
                <th className="py-1 pr-3">error</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {node_diffs.map((n) => (
                <tr key={n.node_id} className="border-b border-border/50">
                  <td className="py-1 pr-3">{n.node_id}</td>
                  <td className={cn("py-1 pr-3", n.status_changed && "text-accent-foreground")}>
                    {n.status_a || "—"} / {n.status_b || "—"}
                  </td>
                  <td className={cn("py-1 pr-3", n.model_changed && "text-accent-foreground")}>
                    {n.model_a || "—"} / {n.model_b || "—"}
                  </td>
                  <td className={cn("py-1 pr-3", n.tool_changed && "text-accent-foreground")}>
                    {n.tool_a || "—"} / {n.tool_b || "—"}
                  </td>
                  <td className={cn("py-1 pr-3", n.latency_delta_ms !== 0 && "text-accent-foreground")}>
                    {delta(n.latency_delta_ms)} ms
                  </td>
                  <td className="py-1 pr-3">
                    {n.output_tokens_a} / {n.output_tokens_b}
                  </td>
                  <td className={cn("py-1 pr-3", n.cost_delta !== 0 && "text-accent-foreground")}>
                    {signedUsd(n.cost_delta)}
                  </td>
                  <td className="py-1 pr-3">
                    {n.retry_count_a} / {n.retry_count_b}
                  </td>
                  <td className="py-1 pr-3">
                    {String(n.fallback_used_a)} / {String(n.fallback_used_b)}
                  </td>
                  <td className="py-1 pr-3 text-destructive">
                    {n.error_a || n.error_b ? `${n.error_a || "—"} / ${n.error_b || "—"}` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {/* Event diff */}
      <Card>
        <CardHeader>
          <CardTitle>Event differences</CardTitle>
        </CardHeader>
        <CardContent className="overflow-auto" tabIndex={0}>
          <table className="w-full text-left text-xs">
            <thead className="text-muted-foreground">
              <tr className="border-b border-border">
                <th className="py-1 pr-3">event type</th>
                <th className="py-1 pr-3">node</th>
                <th className="py-1 pr-3">count A</th>
                <th className="py-1 pr-3">count B</th>
                <th className="py-1 pr-3">changed</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {event_diffs.map((e) => (
                <tr
                  key={`${e.event_type}:${e.node_id}`}
                  className={cn("border-b border-border/50", e.changed && "text-accent-foreground")}
                >
                  <td className="py-1 pr-3">{e.event_type}</td>
                  <td className="py-1 pr-3">{e.node_id || "—"}</td>
                  <td className="py-1 pr-3">{e.count_a}</td>
                  <td className="py-1 pr-3">{e.count_b}</td>
                  <td className="py-1 pr-3">{e.changed ? "yes" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {/* Output diff */}
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle>Output</CardTitle>
          <Badge variant={output_diff.changed ? "destructive" : "success"}>
            {output_diff.changed ? "changed" : "unchanged"}
          </Badge>
        </CardHeader>
        <CardContent className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div>
            <div className="mb-1 text-xs text-muted-foreground">Run A</div>
            <pre tabIndex={0} className="max-h-56 overflow-auto rounded-md bg-background p-3 text-xs">
              {output_diff.output_a_summary}
            </pre>
          </div>
          <div>
            <div className="mb-1 text-xs text-muted-foreground">Run B</div>
            <pre tabIndex={0} className="max-h-56 overflow-auto rounded-md bg-background p-3 text-xs">
              {output_diff.output_b_summary}
            </pre>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
