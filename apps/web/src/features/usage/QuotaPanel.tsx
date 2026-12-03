import { AlertTriangle, Clock, HardDrive, KeyRound, Play, Server } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { KindGlyph, type DataKind } from "@/features/media/modality";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ChargeClassUsage, QuotaMetric, QuotaStatus } from "@/types";

function amount(metric: string, n: number): string {
  if (metric === "upload_bytes") return n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(1)} MB`;
  if (metric === "audio_seconds") return n >= 120 ? `${(n / 60).toFixed(1)} min` : `${n} s`;
  return n.toLocaleString();
}

/** "8 h 12 min", "12 min", "under a minute": time until the daily reset. */
export function untilReset(resetsAt: string, now = Date.now()): string {
  const ms = new Date(resetsAt).getTime() - now;
  if (!Number.isFinite(ms) || ms <= 0) return "now";
  const min = Math.floor(ms / 60_000);
  if (min < 1) return "under a minute";
  const h = Math.floor(min / 60);
  return h > 0 ? `${h} h ${min % 60} min` : `${min} min`;
}

/**
 * Which limits follow the model and which follow the platform
 * (docs/multimodal/quotas.md). Hosted-model limits do not count calls made on
 * the user's own key; platform limits apply to every run, whoever pays for
 * the model.
 */
const HOSTED = new Set(["inference_requests", "tokens", "vision_requests"]);
const GLYPH: Record<string, DataKind | "run" | "store"> = {
  runs: "run", inference_requests: "text", tokens: "text", vision_requests: "image",
  audio_seconds: "audio", document_pages: "pdf", upload_bytes: "store",
};

/** One daily quota: used (solid), in flight (lighter), remaining; state is also written out, never colour alone. */
function Meter({ m }: { m: QuotaMetric }) {
  const glyph = GLYPH[m.metric];
  const icon = glyph === "run" ? <Play className="size-3.5 shrink-0 text-subtle" aria-hidden="true" />
    : glyph === "store" ? <HardDrive className="size-3.5 shrink-0 text-subtle" aria-hidden="true" />
    : glyph ? <KindGlyph kind={glyph} className="text-subtle" /> : null;
  const label = m.label.replace(/ \(Stagehand-hosted models\)$/, "");
  if (m.limit === null) {
    return (
      <div className="flex flex-col gap-1">
        <div className="flex items-baseline justify-between gap-2 text-xs">
          <span className="flex items-center gap-1.5 text-foreground">{icon}{label}</span>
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
        <span className="flex items-center gap-1.5 text-foreground">{icon}{label}</span>
        <span className="font-mono tabular-nums text-muted-foreground">
          <span className="text-foreground">{amount(m.metric, m.used)}</span> / {amount(m.metric, limit)}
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
        {/* A sliver stays visible for any use at all, so "some" never reads as "none". */}
        <span className={cn("h-full origin-left animate-bar-grow rounded-full transition-[width] duration-slow ease-out", tone)} style={{ width: `${m.used > 0 ? Math.max(used * 100, 1.5) : 0}%` }} />
        {flight > 0 && <span className={cn("h-full rounded-full opacity-40 motion-safe:animate-pulse", tone)} style={{ width: `${flight * 100}%` }} />}
      </div>
      <span className={cn("flex items-center gap-1 text-2xs", exhausted ? "text-destructive" : high ? "text-warning" : "text-subtle")}>
        {(exhausted || high) && <AlertTriangle className="size-3" aria-hidden="true" />}
        {exhausted ? "Exhausted for today" : high ? "Above 80% of today's limit" : `${amount(m.metric, Math.max(m.remaining ?? 0, 0))} left today`}
      </span>
    </div>
  );
}

function MeterGroup({ title, hint, metrics }: { title: string; hint: string; metrics: QuotaMetric[] }) {
  if (metrics.length === 0) return null;
  return (
    <section aria-label={title} className="flex flex-col gap-4">
      <div className="flex flex-col gap-0.5">
        <span className="eyebrow">{title}</span>
        <span className="text-2xs text-subtle">{hint}</span>
      </div>
      {metrics.map((m) => <Meter key={m.metric} m={m} />)}
    </section>
  );
}

export function QuotaPanel({ status }: { status: QuotaStatus }) {
  const exhausted = status.metrics.filter((m) => m.limit !== null && (m.remaining ?? 0) <= 0);
  const reset = new Date(status.resets_at);
  // Re-read the clock once a minute so the countdown stays honest while the page is open.
  const [, tick] = useState(0);
  useEffect(() => {
    const t = window.setInterval(() => tick((n) => n + 1), 60_000);
    return () => window.clearInterval(t);
  }, []);
  const rule = status.reset_rule.replace(/^Daily quotas reset at /, "").replace(/\.$/, "");
  const left = untilReset(status.resets_at);
  const hosted = status.metrics.filter((m) => HOSTED.has(m.metric));
  const platform = status.metrics.filter((m) => !HOSTED.has(m.metric));
  const hostedOut = exhausted.some((m) => HOSTED.has(m.metric));
  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>Free tier</b><span aria-hidden="true">/</span>per day</span>
          <CardTitle className="text-base text-foreground">Today's quota</CardTitle>
        </div>
        <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" title={reset.toLocaleString()}>
          <Clock className="size-3.5" aria-hidden="true" />
          Resets in <span className="font-mono text-foreground">{left}</span> ({rule})
          {!status.enabled && <Badge variant="muted">not enforced on this deployment</Badge>}
          {status.exempt_from_user_limits && <Badge variant="info">operator: no per-user limit</Badge>}
        </span>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {exhausted.length > 0 && (
          <div role="status" className="flex flex-col gap-3 rounded-xl border border-destructive/40 bg-destructive/10 p-4 text-sm">
            <span className="flex items-center gap-2 font-medium text-destructive">
              <AlertTriangle className="size-4 shrink-0" aria-hidden="true" />
              {exhausted.map((m) => m.label).join(", ")} {exhausted.length === 1 ? "is" : "are"} used up for today.
            </span>
            <span className="text-xs text-muted-foreground">
              Runs that need {exhausted.length === 1 ? "it" : "them"} stop before any model is called. Nothing is charged and nothing switches to a paid provider on its own. You can:
            </span>
            <ul className="grid gap-2 sm:grid-cols-3">
              <li className="flex flex-col gap-1 rounded-lg border border-border bg-surface/70 p-3">
                <span className="flex items-center gap-1.5 text-xs font-medium text-foreground"><Clock className="size-3.5 text-subtle" aria-hidden="true" /> Wait for the reset</span>
                <span className="text-2xs leading-relaxed text-muted-foreground">Free quota returns in <span className="font-mono text-foreground">{left}</span> ({rule}).</span>
              </li>
              <li className="flex flex-col gap-1 rounded-lg border border-border bg-surface/70 p-3">
                <Link to="/settings/providers#keys" className="flex items-center gap-1.5 text-xs font-medium text-accent-foreground underline-offset-4 hover:underline">
                  <KeyRound className="size-3.5" aria-hidden="true" /> Use your own provider key
                </Link>
                <span className="text-2xs leading-relaxed text-muted-foreground">
                  {hostedOut ? "Model calls on your key are billed by your provider and do not use the hosted-model quota." : "Moves model calls to your provider. It does not raise this platform limit."}
                </span>
              </li>
              <li className="flex flex-col gap-1 rounded-lg border border-border bg-surface/70 p-3">
                <Link to="/settings/providers#self-host" className="flex items-center gap-1.5 text-xs font-medium text-accent-foreground underline-offset-4 hover:underline">
                  <HardDrive className="size-3.5" aria-hidden="true" /> Run Stagehand yourself
                </Link>
                <span className="text-2xs leading-relaxed text-muted-foreground">On your own machine you choose every limit.</span>
              </li>
            </ul>
            {/* The API's own wording of the options, for assistive tech and for exactness. */}
            <ul className="sr-only">
              {status.options_when_exhausted.map((o) => <li key={o.id}>{o.label}</li>)}
            </ul>
          </div>
        )}
        <div className="grid gap-x-10 gap-y-6 md:grid-cols-2">
          <MeterGroup title="Hosted models" hint="Calls to Stagehand-hosted models. Calls on your own key are not counted here." metrics={hosted} />
          <MeterGroup title="Platform" hint="Stagehand's own hardware: applies to every run, whoever pays for the model." metrics={platform} />
        </div>
        {status.provider_credentials.length > 0 && (
          <div className="flex flex-col gap-3 border-t border-border pt-4">
            <div className="flex flex-col gap-0.5">
              <span className="eyebrow">Your provider keys today</span>
              <span className="text-2xs text-subtle">Stagehand's estimate from token counts. Your provider's invoice is the actual amount.</span>
            </div>
            {status.provider_credentials.map((c) => {
              const lim = c.daily_spend_limit_usd;
              const ratio = lim ? Math.min(1, c.estimated_spend_today_usd / lim) : 0;
              return (
                <div key={c.credential_id} className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                    <span className="flex items-center gap-1.5"><KeyRound className="size-3.5 text-subtle" aria-hidden="true" />{c.label} <span className="text-subtle">· {c.provider}</span></span>
                    <span className="font-mono tabular-nums text-muted-foreground">
                      <span className="text-foreground">{usd(c.estimated_spend_today_usd)}</span> est.
                      {c.in_flight_usd > 0 && <span className="text-subtle"> (+{usd(c.in_flight_usd)} in flight)</span>}
                      {" / "}
                      {lim === null ? "no limit" : `${usd(lim)} limit`}
                    </span>
                  </div>
                  {lim !== null && (
                    <div role="meter" aria-label={`Estimated spend on ${c.label}`} aria-valuemin={0} aria-valuemax={lim} aria-valuenow={Math.min(c.estimated_spend_today_usd, lim)}
                         aria-valuetext={`${usd(c.estimated_spend_today_usd)} of ${usd(lim)}`} className="h-1 w-full overflow-hidden rounded-full bg-secondary">
                      <span className={cn("block h-full rounded-full", ratio >= 1 ? "bg-destructive" : ratio >= 0.8 ? "bg-warning" : "bg-violet")} style={{ width: `${c.estimated_spend_today_usd > 0 ? Math.max(ratio * 100, 1.5) : 0}%` }} />
                    </div>
                  )}
                </div>
              );
            })}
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

/** The three ways inference is paid for, in one place (docs/multimodal/quotas.md). */
export function WhoPays() {
  const lanes = [
    { icon: <Server />, tag: "free", variant: "success" as const, title: "Free local inference",
      body: "Stagehand-hosted open models. No per-call charge; the daily quota above is the limit." },
    { icon: <KeyRound />, tag: "you pay your provider", variant: "violet" as const, title: "Your own provider key",
      body: "Billed by your provider at their prices. Figures here are Stagehand's estimate from token counts; your provider's invoice is the actual bill." },
    { icon: <HardDrive />, tag: "your hardware", variant: "muted" as const, title: "Self-hosted",
      body: "On your own installation, inference runs on your machine. You pay for the machine and set the limits." },
  ];
  return (
    <div className="flex flex-col gap-3">
      <ul className="grid gap-3 md:grid-cols-3" aria-label="How inference is paid for">
        {lanes.map((l) => (
          <li key={l.title} className="flex flex-col gap-2 rounded-xl border border-border bg-surface-sunken/60 p-3.5">
            <span className="flex items-center justify-between gap-2">
              <span className="flex size-7 items-center justify-center rounded-lg border border-border bg-surface-raised text-accent-foreground [&_svg]:size-3.5">{l.icon}</span>
              <Badge variant={l.variant}>{l.tag}</Badge>
            </span>
            <span className="text-sm font-medium text-foreground">{l.title}</span>
            <span className="text-xs leading-relaxed text-muted-foreground">{l.body}</span>
          </li>
        ))}
      </ul>
      <p className="text-2xs leading-relaxed text-subtle">
        Stagehand does not sell or mark up model usage and has no paid plans. Connecting a key never makes Stagehand's own hardware unlimited:
        runs, uploads, document pages and transcription keep their daily limits. A paid provider is used only by a step you set to use your key,
        or by a step in auto mode on a key you allowed.
      </p>
    </div>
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
        <span className="index-label"><b>Model calls</b><span aria-hidden="true">/</span>all time</span>
        <CardTitle className="text-base text-foreground">Who pays for model calls</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <WhoPays />
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Model calls by charge">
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
        </div>
        <p className="text-2xs leading-relaxed text-subtle">
          Costs on your own keys are Stagehand's estimate from token counts; your provider's invoice is authoritative.
          "Token counts from provider" shows how many calls reported their own usage; the rest were estimated conservatively.
        </p>
      </CardContent>
    </Card>
  );
}
