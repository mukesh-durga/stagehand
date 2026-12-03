import { AlertCircle, Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  backfillUsage,
  getBillingStatus,
  getUsageEvents,
  getQuotaStatus,
  getUsageSummary,
} from "@/lib/api";
import type { BillingStatus, QuotaStatus, UsageEvent, UsageSummary } from "@/types";
import { ChargeBreakdown, QuotaPanel } from "./QuotaPanel";
import { usd } from "@/lib/format";
import { useModelCatalog } from "@/hooks/useModelCatalog";

function Metric({ title, value, hint }: { title: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 px-5 py-4">
      <dt className="text-xs text-muted-foreground">{title}</dt>
      <dd className="font-mono text-2xl font-medium tabular-nums tracking-tight text-foreground">{value}</dd>
      {hint && <dd className="text-2xs text-subtle">{hint}</dd>}
    </div>
  );
}

export function UsagePage() {
  const catalog = useModelCatalog();
  const [summary, setSummary] = useState<UsageSummary | null>(null);
  const [events, setEvents] = useState<UsageEvent[]>([]);
  const [billing, setBilling] = useState<BillingStatus | null>(null);
  const [quota, setQuota] = useState<QuotaStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [backfilling, setBackfilling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [s, e, b] = await Promise.all([
        getUsageSummary(),
        getUsageEvents(),
        getBillingStatus(),
      ]);
      setSummary(s);
      setEvents(e);
      setBilling(b);
      // Quotas are optional (older APIs lack the endpoint): never fail the page on them.
      setQuota(await getQuotaStatus().catch(() => null));
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 0
          ? "Cannot reach the backend API."
          : "Failed to load usage.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleBackfill = useCallback(async () => {
    setBackfilling(true);
    try {
      await backfillUsage();
      await load();
    } catch {
      setError("Failed to backfill usage.");
    } finally {
      setBackfilling(false);
    }
  }, [load]);

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>Operate</b><span aria-hidden="true">/</span>Usage</span>
          <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Usage</h1>
          <p className="text-sm text-muted-foreground">
            Today's quota, and run, model and tool usage, with who pays for each model call.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" onClick={() => void load()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Button variant="outline" onClick={() => void handleBackfill()} disabled={backfilling} title="Rebuild usage events from past runs">
            {backfilling ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
            Backfill usage
          </Button>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" />
          {error}
        </div>
      )}

      {loading || !summary ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading usage…
        </div>
      ) : (
        <>
          <Card>
            <dl className="grid grid-cols-2 divide-border max-lg:[&>*:nth-child(n+3)]:border-t max-lg:[&>*:nth-child(even)]:border-l lg:grid-cols-5 lg:divide-x">
              <Metric title="Runs" value={summary.total_runs.toLocaleString()} />
              <Metric title="Model calls" value={summary.total_model_calls.toLocaleString()} />
              <Metric title="Tool calls" value={summary.total_tool_calls.toLocaleString()} />
              <Metric title="Total tokens" value={summary.total_tokens.toLocaleString()}
                      hint={`${summary.total_input_tokens.toLocaleString()} in · ${summary.total_output_tokens.toLocaleString()} out`} />
              <Metric
                title={catalog?.provider_mode === "ollama" && summary.total_estimated_cost_usd === 0
                  ? "Model cost (local)"
                  : catalog?.provider_mode === "mock" ? "Simulated cost" : "Est. cost"}
                value={catalog?.provider_mode === "ollama" && summary.total_estimated_cost_usd === 0
                  ? "Free"
                  : usd(summary.total_estimated_cost_usd)}
                hint={catalog?.provider_mode === "ollama" && summary.total_estimated_cost_usd === 0 ? "local inference, no API charge" : undefined}
              />
            </dl>
          </Card>

          {quota && <QuotaPanel status={quota} />}
          {summary.by_charge_class && <ChargeBreakdown byClass={summary.by_charge_class} />}

          {/* Billing card */}
          {billing && (
            <Card>
              <CardHeader className="flex-row items-center justify-between">
                <CardTitle>Billing</CardTitle>
                <Badge variant={billing.mode === "stripe_test" ? "success" : "muted"}>
                  {billing.mode === "stripe_test" ? "Billing enabled" : "Usage-only mode"}
                </Badge>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                {billing.mode === "stripe_test"
                  ? "Checkout is enabled for this workspace."
                  : "Usage is tracked for this workspace."}
              </CardContent>
            </Card>
          )}

          {/* Cost by model */}
          {Object.keys(summary.cost_by_model).length > 0 && (
            <Card>
              <CardHeader>
                <CardTitle>Cost by model</CardTitle>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-2 text-xs">
                {Object.entries(summary.cost_by_model).map(([m, c]) => (
                  <span key={m} className="rounded bg-secondary px-2 py-1">
                    <span className="text-accent-foreground">{m}</span>: {usd(c)}
                  </span>
                ))}
              </CardContent>
            </Card>
          )}

          {/* Events table */}
          <Card>
            <CardHeader>
              <CardTitle>Usage events ({events.length})</CardTitle>
            </CardHeader>
            <CardContent className="overflow-auto" tabIndex={0} role="region" aria-label="Usage events">
              {events.length === 0 ? (
                <span className="text-sm text-muted-foreground">
                  No usage yet. Run a workflow, then click “Backfill usage”.
                </span>
              ) : (
                <table className="w-full text-left text-xs">
                  <thead className="text-muted-foreground">
                    <tr className="border-b border-border">
                      <th className="py-1 pr-3">type</th>
                      <th className="py-1 pr-3">model / tool</th>
                      <th className="py-1 pr-3">tokens</th>
                      <th className="py-1 pr-3">cost</th>
                      <th className="py-1 pr-3">when</th>
                    </tr>
                  </thead>
                  <tbody className="font-mono">
                    {events.map((e) => (
                      <tr key={e.id} className="border-b border-border/50">
                        <td className="py-1 pr-3">{e.event_type}</td>
                        <td className="py-1 pr-3">{e.model_name || e.tool_name || "—"}</td>
                        <td className="py-1 pr-3">{e.total_tokens || "—"}</td>
                        <td className="py-1 pr-3">
                          {e.estimated_cost_usd ? usd(e.estimated_cost_usd) : "—"}
                        </td>
                        <td className="py-1 pr-3 text-muted-foreground">
                          {new Date(e.created_at).toLocaleString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
