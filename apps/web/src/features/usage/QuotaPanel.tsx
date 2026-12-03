import { AlertTriangle, Clock } from "lucide-react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ChargeClassUsage, QuotaMetric, QuotaStatus } from "@/types";

function amount(metric: string, n: number): string {
  if (metric === "upload_bytes") return n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(1)} MB`;
  if (metric === "audio_seconds") return n >= 120 ? `${(n / 60).toFixed(1)} min` : `${n} s`;
  return n.toLocaleString();
}

/** One daily quota: used (solid), in flight (lighter), remaining; state is also written out, never colour alone. */
function Meter({ m }: { m: QuotaMetric }) {
  if (m.limit === null) {
    return (
      <div className="flex flex-col gap-1">
        <div className="flex items-baseline justify-between gap-2 text-xs">
          <span className="text-foreground">{m.label}</span>
          <span className="font-mono tabular-nums text-muted-foreground">{amount(m.metric, m.used)} · no limit</span>
        </div>
      </div>
    );
  }
  const limit = Math.max(m.limit, 0);
  const used = limit ? Math.min(1, m.used / limit) : 1;
  const flight = limit ? Math.min(1 - used, m.in_flight / limit) : 0;
  const exhausted = (m.remaining ?? 0) <= 0;
  const high = !exhausted && used + flight >= 0.8;
  const tone = exhausted ? "bg-destructive" : high ? "bg-warning" : "bg-violet";
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-foreground">{m.label}</span>
        <span className="font-mono tabular-nums text-muted-foreground">
          {amount(m.metric, m.used)} / {amount(m.metric, limit)}
          {m.in_flight > 0 && <span className="text-subtle"> (+{amount(m.metric, m.in_flight)} in flight)</span>}
        </span>
      </div>
      <div
        role="meter"
        aria-label={m.label}
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={Math.min(m.used, limit)}
        aria-valuetext={`${amount(m.metric, m.used)} of ${amount(m.metric, limit)} used${exhausted ? ", exhausted" : ""}`}
        className="flex h-1.5 w-full gap-0.5 overflow-hidden rounded-full bg-secondary"
      >
        <span className={cn("h-full rounded-full", tone)} style={{ width: `${used * 100}%` }} />
        {flight > 0 && <span className={cn("h-full rounded-full opacity-40", tone)} style={{ width: `${flight * 100}%` }} />}
      </div>
      {(exhausted || high) && (
        <span className={cn("flex items-center gap-1 text-2xs", exhausted ? "text-destructive" : "text-warning")}>
          <AlertTriangle className="size-3" aria-hidden="true" />
          {exhausted ? "Exhausted for today" : "Above 80% of today's limit"}
        </span>
      )}
    </div>
  );
}

export function QuotaPanel({ status }: { status: QuotaStatus }) {
  const exhausted = status.metrics.filter((m) => m.limit !== null && (m.remaining ?? 0) <= 0);
  const reset = new Date(status.resets_at);
  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>Today's quota</CardTitle>
        <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Clock className="size-3.5" aria-hidden="true" />
          Resets {reset.toLocaleString()} ({status.reset_rule.replace(/^Daily quotas reset at /, "").replace(/\.$/, "")})
          {!status.enabled && <Badge variant="muted">not enforced on this deployment</Badge>}
          {status.exempt_from_user_limits && <Badge variant="info">operator: no per-user limit</Badge>}
        </span>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {exhausted.length > 0 && (
          <div role="status" className="flex flex-col gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2.5 text-sm">
            <span className="flex items-center gap-2 font-medium text-destructive">
              <AlertTriangle className="size-4" aria-hidden="true" />
              {exhausted.map((m) => m.label).join(", ")} {exhausted.length === 1 ? "is" : "are"} used up for today.
            </span>
            <ul className="flex flex-col gap-1 pl-6 text-xs text-muted-foreground">
              {status.options_when_exhausted.map((o) => (
                <li key={o.id} className="list-disc">
                  {o.id === "own_provider" ? (
                    <>
                      {o.label.split("(")[0]}
                      (<Link className="text-accent-foreground underline underline-offset-2" to="/settings/providers">Models and providers</Link>);
                      {o.label.split(";").slice(1).join(";")}
                    </>
                  ) : (
                    o.label
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="grid gap-x-8 gap-y-4 md:grid-cols-2">
          {status.metrics.map((m) => (
            <Meter key={m.metric} m={m} />
          ))}
        </div>
        {status.provider_credentials.length > 0 && (
          <div className="flex flex-col gap-2 border-t border-border pt-4">
            <span className="text-xs font-medium text-foreground">Your provider keys today (Stagehand's estimate)</span>
            {status.provider_credentials.map((c) => (
              <div key={c.credential_id} className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                <span>{c.label} <span className="text-subtle">· {c.provider}</span></span>
                <span className="font-mono tabular-nums text-muted-foreground">
                  {usd(c.estimated_spend_today_usd)}
                  {c.in_flight_usd > 0 && <span className="text-subtle"> (+{usd(c.in_flight_usd)} in flight)</span>}
                  {" / "}
                  {c.daily_spend_limit_usd === null ? "no limit" : usd(c.daily_spend_limit_usd)}
                </span>
              </div>
            ))}
          </div>
        )}
        <ul className="flex flex-col gap-1 border-t border-border pt-3 text-2xs leading-relaxed text-subtle">
          {status.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

const CLASS_ORDER = ["local_free", "your_provider", "platform_provider", "simulated", "unknown", "unclassified"];
const CLASS_TAG: Record<string, { variant: "success" | "warning" | "info" | "muted" | "violet"; word: string }> = {
  local_free: { variant: "success", word: "free" },
  your_provider: { variant: "violet", word: "billed by your provider" },
  platform_provider: { variant: "info", word: "estimated" },
  simulated: { variant: "muted", word: "not money" },
  unknown: { variant: "warning", word: "price unknown" },
  unclassified: { variant: "muted", word: "older runs" },
};

/** Model calls split by who (if anyone) charges for them. */
export function ChargeBreakdown({ byClass }: { byClass: Record<string, ChargeClassUsage> }) {
  const rows = CLASS_ORDER.filter((c) => byClass[c]).map((c) => [c, byClass[c]] as const);
  if (rows.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Who pays for model calls</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto" tabIndex={0} role="region" aria-label="Model calls by charge">
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr className="border-b border-border">
              <th className="py-1.5 pr-3 font-medium">Charge</th>
              <th className="py-1.5 pr-3 text-right font-medium">Calls</th>
              <th className="py-1.5 pr-3 text-right font-medium">Tokens</th>
              <th className="py-1.5 pr-3 text-right font-medium">Token counts from provider</th>
              <th className="py-1.5 text-right font-medium">Cost</th>
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {rows.map(([c, v]) => (
              <tr key={c} className="border-b border-border/50">
                <td className="py-2 pr-3 font-sans">
                  <span className="flex flex-wrap items-center gap-2">
                    {v.label}
                    <Badge variant={CLASS_TAG[c]?.variant ?? "muted"}>{CLASS_TAG[c]?.word ?? c}</Badge>
                  </span>
                </td>
                <td className="py-2 pr-3 text-right">{v.calls.toLocaleString()}</td>
                <td className="py-2 pr-3 text-right">{v.tokens.toLocaleString()}</td>
                <td className="py-2 pr-3 text-right">{v.provider_reported_calls}/{v.calls}</td>
                <td className="py-2 text-right">
                  {c === "local_free" ? "free" : c === "simulated" ? `${usd(v.estimated_cost_usd)} (simulated)` : usd(v.estimated_cost_usd)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-3 text-2xs leading-relaxed text-subtle">
          Costs on your own keys are Stagehand's estimate from token counts; your provider's invoice is authoritative.
          "Token counts from provider" shows how many calls reported their own usage; the rest were estimated conservatively.
        </p>
      </CardContent>
    </Card>
  );
}
