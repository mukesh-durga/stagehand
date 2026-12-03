import { AlertCircle, Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { getOpsOverview } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { OpsOverview } from "@/types";

const fmt = (v: number | null | undefined, unit = "") =>
  v == null ? "—" : `${Math.round(v).toLocaleString()}${unit}`;

function Stat({ label, value, tone }: { label: string; value: React.ReactNode; tone?: "bad" | "warn" }) {
  return (
    <div className="flex flex-col">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span
        className={cn(
          "text-lg font-semibold",
          tone === "bad" && "text-destructive",
          tone === "warn" && "text-warning",
        )}
      >
        {value}
      </span>
    </div>
  );
}

/** Operations: queue saturation, worker liveness, run health, providers, routing. */
const hourLabel = (iso: string) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric" });

export function OpsPage() {
  const [data, setData] = useState<OpsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setData(await getOpsOverview());
      setError(null);
    } catch {
      setError("Failed to load operations overview.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), 10_000); // live-ish refresh
    return () => clearInterval(id);
  }, [load]);

  if (loading && !data) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading operations…
      </div>
    );
  }
  if (!data) {
    return (
      <div className="flex items-center gap-2 text-sm text-destructive">
        <AlertCircle className="h-4 w-4" /> {error}
      </div>
    );
  }

  const { queue, runs, workers, trend, providers, routing } = data;
  const sat = queue?.capacity.saturation ?? 0;
  const maxTrend = Math.max(1, ...trend.map((t) => t.completed + t.not_completed));
  const scored = routing.filter((r) => r.pulls > 0);
  const unscored = routing.length - scored.length;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>Operate</b><span aria-hidden="true">/</span>Operations</span>
          <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Operations</h1>
        </div>
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          your runs, last {data.window_hours}h · refreshes every 10s
          <Button size="sm" variant="outline" onClick={() => void load()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
        </div>
      </div>
      {error && <div className="text-xs text-destructive">{error}</div>}

      {!queue || !workers ? (
        <Card>
          <CardContent className="py-4 text-sm text-muted-foreground">
            Platform-wide queue and worker health are visible to administrators only. The
            figures below cover your own runs.
          </CardContent>
        </Card>
      ) : (
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Queue (all tenants)</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="h-2 w-full overflow-hidden rounded-full bg-secondary" aria-hidden>
              <div
                className={cn(
                  "h-full rounded-full",
                  sat >= 0.9 ? "bg-destructive" : sat >= 0.7 ? "bg-warning" : "bg-success",
                )}
                style={{ width: `${Math.min(100, sat * 100)}%` }}
              />
            </div>
            <span className="text-xs text-muted-foreground">
              {queue.capacity.active} active of {queue.capacity.max_inflight_runs} admitted capacity (
              {(sat * 100).toFixed(1)}% saturated)
            </span>
            <div className="grid grid-cols-4 gap-3">
              <Stat label="Queued" value={queue.runs.queued} />
              <Stat label="Running" value={queue.runs.running} />
              <Stat label="Pending msgs" value={fmt(queue.stream?.pending)} />
              <Stat
                label="Dead letters"
                value={fmt(queue.stream?.dead_letter_length)}
                tone={(queue.stream?.dead_letter_length ?? 0) > 0 ? "bad" : undefined}
              />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Workers ({workers.length} live)</CardTitle>
          </CardHeader>
          <CardContent>
            {workers.length === 0 ? (
              <span className="text-sm text-muted-foreground">
                No worker has reported in the last 30 seconds.
              </span>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="py-1 font-medium">Worker</th>
                    <th className="py-1 font-medium">Last seen</th>
                    <th className="py-1 font-medium">Completed</th>
                    <th className="py-1 font-medium">Recovered</th>
                  </tr>
                </thead>
                <tbody className="font-mono">
                  {workers.map((w) => (
                    <tr key={w.worker_id} className="border-t border-border">
                      <td className="py-1">{w.worker_id.split(":").slice(-1)[0]}</td>
                      <td className="py-1">{w.seconds_since_seen}s ago</td>
                      <td className="py-1">{w.stats?.completed ?? 0}</td>
                      <td className="py-1">{w.stats?.recovered ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </CardContent>
        </Card>
      </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Run health</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <Stat label="Runs" value={runs.total} />
            <Stat label="Completed" value={runs.completed} />
            <Stat label="Failed" value={runs.failed} tone={runs.failed ? "bad" : undefined} />
            <Stat label="Recovered" value={runs.recovered} />
            <Stat
              label="Needs reconciliation"
              value={runs.needs_reconciliation}
              tone={runs.needs_reconciliation ? "warn" : undefined}
            />
            <Stat label="Budget stops" value={runs.budget_exceeded} />
            <Stat label="Dead-lettered" value={runs.dead_lettered} tone={runs.dead_lettered ? "bad" : undefined} />
            <Stat label="p50 end-to-end" value={fmt(runs.e2e_p50_ms, " ms")} />
            <Stat label="p95 end-to-end" value={fmt(runs.e2e_p95_ms, " ms")} />
            <Stat label="p95 queue wait" value={fmt(runs.queue_wait_p95_ms, " ms")} />
          </div>
          {trend.length > 0 && (
            <div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-xs text-muted-foreground">Finished runs per hour</span>
                <span className="flex items-center gap-3 text-2xs text-subtle">
                  <span className="flex items-center gap-1.5"><span className="size-2 rounded-sm bg-success" />completed</span>
                  <span className="flex items-center gap-1.5"><span className="size-2 rounded-sm bg-destructive/70" />other</span>
                </span>
              </div>
              {/* One column per hour that had runs; columns keep a fixed width however few there are. */}
              <ul className="mt-2 flex h-28 items-end gap-1.5 border-b border-border" aria-label="Runs finished per hour">
                {trend.map((t) => {
                  const total = t.completed + t.not_completed;
                  return (
                    <li
                      key={t.hour}
                      className="group flex h-full w-full max-w-9 flex-col items-center justify-end gap-1"
                      title={`${new Date(t.hour).toLocaleString()}: ${t.completed} completed, ${t.not_completed} other`}
                    >
                      <span className="font-mono text-2xs tabular-nums text-muted-foreground">{total}</span>
                      <span className="flex w-full flex-col justify-end gap-0.5 overflow-hidden rounded-t-[4px]" style={{ height: `${Math.max(3, (total / maxTrend) * 80)}px` }}>
                        {t.not_completed > 0 && <span className="bg-destructive/70" style={{ flexGrow: t.not_completed }} />}
                        {t.completed > 0 && <span className="bg-success/85 transition-colors group-hover:bg-success" style={{ flexGrow: t.completed }} />}
                      </span>
                    </li>
                  );
                })}
              </ul>
              <div className="mt-1 flex justify-between font-mono text-2xs text-subtle">
                <span>{hourLabel(trend[0].hour)}</span>
                {trend.length > 1 && <span>{hourLabel(trend[trend.length - 1].hour)}</span>}
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Model providers</CardTitle>
          </CardHeader>
          <CardContent>
            {providers.length === 0 ? (
              <span className="text-sm text-muted-foreground">
                No model calls in this window
                {data.provider_source === "unavailable" ? " (trace store unavailable)" : ""}.
              </span>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="py-1 font-medium">Model</th>
                    <th className="py-1 font-medium">Calls</th>
                    <th className="py-1 font-medium">Avg</th>
                    <th className="py-1 font-medium">p95</th>
                    <th className="py-1 font-medium">Tokens</th>
                  </tr>
                </thead>
                <tbody className="font-mono">
                  {providers.map((p) => (
                    <tr key={p.model} className="border-t border-border">
                      <td className="py-1">{p.model}</td>
                      <td className="py-1">{p.calls}</td>
                      <td className="py-1">{fmt(p.avg_ms, " ms")}</td>
                      <td className="py-1">{fmt(p.p95_ms, " ms")}</td>
                      <td className="py-1">{p.tokens.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Adaptive routing</CardTitle>
          </CardHeader>
          <CardContent>
            {routing.length === 0 ? (
              <span className="text-sm text-muted-foreground">No routing feedback yet.</span>
            ) : (
              <div className="flex flex-col gap-3">
                {scored.length > 0 && (
                  <ul className="flex flex-col gap-1.5 text-xs">
                    {scored.map((r) => (
                      <li key={`${r.route_key}:${r.model}`} className="flex items-center gap-2">
                        <Badge variant="muted">{r.model}</Badge>
                        <span className="truncate font-mono text-muted-foreground">
                          {r.route_key.split(":").slice(-1)[0]}
                        </span>
                        <span className="ml-auto whitespace-nowrap font-mono tabular-nums">
                          {r.pulls} pulls · reward {r.avg_reward.toFixed(3)} · quality {r.avg_quality.toFixed(3)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
                {unscored > 0 && (
                  <p className="text-xs leading-relaxed text-muted-foreground">
                    {unscored} model and route {unscored === 1 ? "pair has" : "pairs have"} been chosen but not scored yet. A reward is recorded when a run is evaluated.
                  </p>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
