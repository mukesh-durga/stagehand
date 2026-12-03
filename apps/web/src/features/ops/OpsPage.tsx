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
              <span className="text-xs text-muted-foreground">Finished runs per hour</span>
              <div className="mt-1 flex h-20 items-end gap-1" role="img" aria-label="Runs finished per hour">
                {trend.map((t) => (
                  <div
                    key={t.hour}
                    className="flex flex-1 flex-col justify-end"
                    title={`${new Date(t.hour).toLocaleString()}: ${t.completed} completed, ${t.not_completed} other`}
                  >
                    <div className="bg-destructive/60" style={{ height: `${(t.not_completed / maxTrend) * 80}px` }} />
                    <div className="bg-success" style={{ height: `${(t.completed / maxTrend) * 80}px` }} />
                  </div>
                ))}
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
              <ul className="flex flex-col gap-1 text-xs">
                {routing.map((r) => (
                  <li key={`${r.route_key}:${r.model}`} className="flex items-center gap-2">
                    <Badge variant="muted">{r.model}</Badge>
                    <span className="truncate font-mono text-muted-foreground">
                      {r.route_key.split(":").slice(-1)[0]}
                    </span>
                    <span className="ml-auto">
                      {r.pulls} pulls · reward {r.avg_reward.toFixed(3)} · quality {r.avg_quality.toFixed(3)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
