import {
  Activity, ArrowRight, ArrowUpRight, Boxes, CircleCheck, Coins, Cpu, Gauge, LayoutTemplate, LifeBuoy, Plus, RefreshCw, ShieldAlert,
  Sparkles, Timer, Workflow as WorkflowIcon, type LucideIcon,
} from "lucide-react";
import { lazy, Suspense, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { BarList, LineChart, Ring, SERIES, Sparkline } from "@/components/ui/charts";
import { LoadingBlock, Skeleton } from "@/components/ui/loading";
import { ErrorState } from "@/components/ui/states";
import { STATE_TONES, StatusDot, StatusGlyph, StatusPill, toExecState, type ExecState } from "@/components/ui/status";
import { TBody, TD, TH, THead, TR, Table } from "@/components/ui/table";
import { usePolling } from "@/hooks/usePolling";
import { getOpsOverview, getUsageSummary, listRuns, listWorkflows, serviceHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/auth";
import { formatCost, type CostKind } from "@/lib/format";
import { useModelCatalog } from "@/hooks/useModelCatalog";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/stores/appStore";
import { useRunTrace } from "@/features/runs/useRunTrace";
import { ACTIVE_STATUSES, type NodeRunState } from "@/lib/runTrace";
import type { WorkflowRun } from "@/types";

const RunGraph = lazy(() => import("@/features/runs/RunGraph").then((m) => ({ default: m.RunGraph })));

const ms = (v: number | null | undefined) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(v >= 10_000 ? 0 : 1)} s` : `${Math.round(v)} ms`);
const usd = (v: number | null | undefined) => (v == null ? "—" : v === 0 ? "$0" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);
const ago = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
};
const runState = (r: WorkflowRun): ExecState =>
  r.status === "completed" && r.recovered ? "recovered" : r.termination_reason === "budget_exceeded" ? "budget_exceeded" : toExecState(r.status);

function Panel({ title, description, action, children, className, icon: Icon }: {
  title: string; description?: string; action?: React.ReactNode; children: React.ReactNode; className?: string; icon?: LucideIcon;
}) {
  return (
    <Card className={cn("flex flex-col", className)}>
      <CardHeader className="flex-row items-start justify-between gap-3 space-y-0 px-5 pb-3 pt-4">
        <div className="flex min-w-0 flex-col gap-0.5">
          <CardTitle className="flex items-center gap-2 text-sm text-foreground">
            {Icon && <Icon className="size-4 text-accent-foreground" aria-hidden="true" />}{title}
          </CardTitle>
          {description && <CardDescription className="text-xs">{description}</CardDescription>}
        </div>
        {action}
      </CardHeader>
      <CardContent className="flex flex-1 flex-col px-5 pb-5">{children}</CardContent>
    </Card>
  );
}

const phaseState = (s: NodeRunState): ExecState =>
  s.phase === "running" ? (s.retries > 0 ? "retrying" : "running")
    : s.phase === "completed" ? (s.starts > 1 ? "recovered" : "completed")
    : s.phase === "reused" ? "recovered"
    : s.phase === "needs_reconciliation" ? "reconciliation"
    : (s.phase as ExecState);

/**
 * The run to look at right now: the active one if any, else the latest. Its
 * graph and steps come from the same trace feed the debugger uses, live over
 * WebSocket while the run is active. Nothing here is simulated.
 */
function RunSpotlight({ run, name }: { run: WorkflowRun; name: string }) {
  const live = ACTIVE_STATUSES.has(run.status);
  const trace = useRunTrace(run.id, { history: true, live, final: !live });
  const steps = useMemo(
    () => Object.values(trace.states).filter((s) => s.startedAt != null || s.phase === "skipped").sort((a, b) => (a.startedAt ?? Infinity) - (b.startedAt ?? Infinity)),
    [trace.states],
  );
  const done = steps.filter((s) => ["completed", "reused", "skipped"].includes(s.phase)).length;
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border px-5 py-3">
        <span className="index-label"><b>{live ? "Live run" : "Latest run"}</b></span>
        <Link to={`/runs/${run.id}`} className="min-w-0 truncate text-sm font-medium text-foreground hover:text-accent-foreground">{name}</Link>
        <StatusPill state={runState(run)} />
        {(run.attempt_count ?? 0) > 1 && <Badge variant="cyan">attempt {run.attempt_count}</Badge>}
        <span className="ml-auto flex items-center gap-3 font-mono text-xs text-subtle">
          <span>{run.id.slice(0, 8)}</span>
          <span>{ago(run.started_at ?? run.created_at)}</span>
          <Link to={`/runs/${run.id}`} className="inline-flex items-center gap-1 font-sans text-accent-foreground hover:underline">Open debugger <ArrowUpRight className="size-3" /></Link>
        </span>
      </div>
      <div className="grid 2xl:grid-cols-[1fr_260px]">
        <div className="min-w-0 p-3">
          <Suspense fallback={<Skeleton className="h-[clamp(190px,48vw,316px)] w-full rounded-lg" />}>
            <RunGraph run={run} states={trace.states} selected={null} onSelect={() => undefined} height="clamp(190px, 48vw, 316px)" legend={false} />
          </Suspense>
        </div>
        <div className="flex flex-col border-t border-border 2xl:border-l 2xl:border-t-0">
          <ol className="flex flex-1 flex-col gap-0.5 p-3" aria-label="Steps of this run">
            {trace.historyLoading && steps.length === 0 && <li><LoadingBlock label="Loading steps" rows={3} /></li>}
            {!trace.historyLoading && steps.length === 0 && <li className="px-2 py-3 text-xs text-subtle">{live ? "Waiting for the first step…" : "No steps were recorded for this run."}</li>}
            {steps.slice(0, 7).map((s) => {
              const st = phaseState(s);
              return (
                <li key={s.nodeId} className="flex items-center gap-2.5 rounded-md px-2 py-1.5 text-xs">
                  <StatusGlyph state={st} />
                  <span className={cn("min-w-0 flex-1 truncate", st === "skipped" ? "text-subtle" : "text-foreground")}>{s.nodeId}</span>
                  {s.models.length > 0 && <span className="hidden truncate font-mono text-2xs text-subtle sm:inline">{s.models[s.models.length - 1]}</span>}
                  <span className="shrink-0 font-mono text-2xs tabular-nums text-muted-foreground">{s.latencyMs != null ? ms(s.latencyMs) : STATE_TONES[st].label.toLowerCase()}</span>
                </li>
              );
            })}
            {steps.length > 7 && <li className="px-2 py-1 text-2xs text-subtle">+ {steps.length - 7} more steps</li>}
          </ol>
          {steps.length > 0 && (
            <div className="flex items-center gap-3 border-t border-border px-5 py-3">
              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-overlay">
                <div className={cn("h-full rounded-full transition-[width] duration-slower ease-out", live ? "bg-violet" : "bg-success")} style={{ width: `${(done / steps.length) * 100}%` }} />
              </div>
              <span className="font-mono text-2xs tabular-nums text-muted-foreground">{done} / {steps.length} steps</span>
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}

function Onboarding() {
  const steps = [
    { icon: LayoutTemplate, title: "Clone a template", body: "Start from a ready-made agent workflow.", to: "/templates", cta: "Browse templates" },
    { icon: WorkflowIcon, title: "Shape it on the canvas", body: "Add agents, tools and routers; set budgets and retries.", to: "/workflows/new", cta: "Open the builder" },
    { icon: Activity, title: "Run and watch it live", body: "Every node, model call and tool call streams in as it happens.", to: "/workflows", cta: "Your workflows" },
  ];
  return (
    <Card variant="accent" className="overflow-hidden">
      <div className="flex flex-col gap-6 p-6 md:p-8">
        <div className="flex flex-col gap-2">
          <Badge variant="violet" className="w-fit"><Sparkles className="size-3" /> Getting started</Badge>
          <h2 className="text-2xl font-semibold tracking-tight">Your runtime is ready. Nothing has run yet.</h2>
          <p className="max-w-xl text-sm text-muted-foreground">
            This dashboard fills in from your own runs: throughput, latency, recoveries, routing and cost. No sample numbers are shown here.
          </p>
        </div>
        <ol className="grid gap-3 md:grid-cols-3">
          {steps.map((s, i) => (
            <li key={s.title} className="flex flex-col gap-3 rounded-xl border border-border bg-surface-sunken/60 p-4 transition-colors duration-base hover:border-border-strong">
              <div className="flex items-center gap-2">
                <span className="flex size-7 items-center justify-center rounded-lg border border-border bg-surface-raised font-mono text-xs text-accent-foreground">{i + 1}</span>
                <s.icon className="size-4 text-subtle" aria-hidden="true" />
              </div>
              <div><p className="text-sm font-medium">{s.title}</p><p className="text-xs text-muted-foreground">{s.body}</p></div>
              <Link to={s.to} className="mt-auto inline-flex items-center gap-1 text-xs font-medium text-accent-foreground hover:underline">
                {s.cta} <ArrowRight className="size-3" />
              </Link>
            </li>
          ))}
        </ol>
      </div>
    </Card>
  );
}

/** The runtime command center (Phase 31). Live data only; admin-only panels are hidden for other users. */
/** Local inference is free and simulated (mock) cost is labelled; never shown as API spend. */
function costTile(data: { total_estimated_cost_usd: number; total_tokens: number } | null | undefined, provider: string | undefined) {
  if (!data) return { label: "Estimated cost", value: null, hint: undefined };
  const tokens = `${data.total_tokens.toLocaleString()} tokens · all time`;
  if (provider === "ollama" && data.total_estimated_cost_usd === 0) {
    return { label: "Model cost", value: "Free", hint: `local inference (Ollama) · ${tokens}` };
  }
  if (provider === "mock") {
    return { label: "Simulated cost", value: usd(data.total_estimated_cost_usd), hint: `mock provider · ${tokens}` };
  }
  return { label: "Estimated cost", value: usd(data.total_estimated_cost_usd), hint: tokens };
}

export function DashboardPage() {
  const user = getCurrentUser();
  const isAdmin = user?.role === "admin";
  const catalog = useModelCatalog();
  const [hours, setHours] = useState("24");
  const backendStatus = useAppStore((s) => s.backendStatus);
  const dbStatus = useAppStore((s) => s.dbStatus);
  const healthError = useAppStore((s) => s.healthError);

  const overview = usePolling(() => getOpsOverview(Number(hours)), 15_000, [hours]);
  const runs = usePolling(() => listRuns(), 5_000);
  const workflows = usePolling(() => listWorkflows(), 60_000);
  const usage = usePolling(() => getUsageSummary(), 60_000);
  const infra = usePolling(async () => {
    const [redis, ch] = await Promise.allSettled([serviceHealth("redis"), serviceHealth("clickhouse")]);
    return {
      redis: redis.status === "fulfilled" ? redis.value.status : "error",
      clickhouse: ch.status === "fulfilled" ? ch.value.status : "error",
    };
  }, 30_000);

  const allRuns = runs.data ?? [];
  const active = allRuns.filter((r) => r.status === "queued" || r.status === "running");
  const recent = allRuns.slice(0, 8);
  const spotlight = active[0] ?? allRuns[0];
  const wfName = useMemo(() => new Map((workflows.data ?? []).map((w) => [w.id, w.name])), [workflows.data]);
  const o = overview.data;
  const trend = o?.trend ?? [];
  const totalRuns = o?.runs.total ?? 0;
  const success = o && totalRuns ? (o.runs.completed / totalRuns) * 100 : null;
  const fresh = !runs.loading && !overview.loading && allRuns.length === 0 && (workflows.data?.length ?? 0) === 0;
  const cost = costTile(usage.data, catalog?.provider_mode);
  // Rows with no evaluated pulls have no reward to show yet.
  const routed = (o?.routing ?? []).filter((r) => r.pulls > 0);
  const costKind: CostKind = catalog?.provider_mode === "ollama" ? "local" : catalog?.provider_mode === "mock" ? "simulated" : "none";

  const activity = useMemo(() => allRuns.slice(0, 12).map((r) => {
    const st = runState(r);
    const verb = { completed: "completed", recovered: "recovered and completed", failed: "failed", running: "is running", queued: "was queued",
      cancelled: "was cancelled", reconciliation: "needs reconciliation", budget_exceeded: "hit its budget", dead_lettered: "was dead-lettered" }[st as string] ?? r.status;
    return { id: r.id, st, text: `${wfName.get(r.workflow_id) ?? "Workflow"} ${verb}`, when: r.completed_at ?? r.started_at ?? r.created_at };
  }), [allRuns, wfName]);

  if (fresh) {
    return (
      <div className="mx-auto flex max-w-6xl flex-col gap-6">
        <PageTitle hours={hours} setHours={setHours} onRefresh={() => { overview.refresh(); runs.refresh(); }} />
        <Onboarding />
        <HealthPanel backend={backendStatus} db={dbStatus} infra={infra.data} error={healthError} catalog={catalog} wide />
      </div>
    );
  }

  const kpis: { label: string; icon: LucideIcon; value: string | null; hint?: string; spark?: number[]; color?: string; tone?: string }[] = [
    { label: `Runs · ${hours === "168" ? "7d" : `${hours}h`}`, icon: Activity, value: o ? totalRuns.toLocaleString() : null, hint: o ? `${o.runs.active} active now` : undefined,
      spark: trend.map((t) => t.completed + t.not_completed), color: SERIES[0] },
    { label: "Success rate", icon: CircleCheck, value: success == null ? (o ? "—" : null) : `${success.toFixed(1)}%`, hint: o ? `${o.runs.completed} of ${totalRuns} completed` : undefined,
      spark: trend.map((t) => (t.completed + t.not_completed ? (100 * t.completed) / (t.completed + t.not_completed) : 0)), color: SERIES[1],
      tone: success != null && success < 90 ? "text-warning" : undefined },
    { label: "p95 end-to-end", icon: Timer, value: o ? ms(o.runs.e2e_p95_ms) : null, hint: o ? `p50 ${ms(o.runs.e2e_p50_ms)} · queue wait p95 ${ms(o.runs.queue_wait_p95_ms)}` : undefined },
    { label: "Recovered runs", icon: LifeBuoy, value: o ? String(o.runs.recovered) : null, hint: "completed after a worker was replaced", tone: o?.runs.recovered ? "text-cyan" : undefined },
    { label: cost.label, icon: Coins, value: cost.value, hint: cost.hint },
  ];

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-5">
      <PageTitle hours={hours} setHours={setHours} onRefresh={() => { overview.refresh(); runs.refresh(); usage.refresh(); }} />
      {overview.error && <ErrorState title="Could not load runtime metrics" message={overview.error} onRetry={overview.refresh} />}

      {/* One band of key numbers, divided by hairlines rather than boxed one by one. */}
      <Card aria-label="Key metrics" role="region" className="grid grid-cols-2 overflow-hidden md:grid-cols-3 xl:grid-cols-5">
        {kpis.map((k) => (
          <div key={k.label} className="relative flex min-h-[112px] flex-col gap-2 border-b border-r border-border p-4 last:border-r-0 xl:border-b-0">
            <span className="flex items-center gap-2 text-xs text-muted-foreground"><k.icon className="size-3.5 text-subtle" aria-hidden="true" />{k.label}</span>
            {k.value === null ? <Skeleton className="h-8 w-24" /> : (
              <span className={cn("animate-fade-in font-mono text-[1.65rem] font-medium leading-none tracking-[-0.03em] tabular-nums", k.tone ?? "text-foreground")}>{k.value}</span>
            )}
            {k.hint && <span className="text-2xs leading-snug text-subtle">{k.hint}</span>}
            {k.spark && k.spark.length > 1 && <Sparkline className="mt-auto" label={`${k.label} by hour`} values={k.spark} color={k.color} />}
          </div>
        ))}
      </Card>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="flex min-w-0 flex-col gap-5">
          {spotlight ? <RunSpotlight key={spotlight.id} run={spotlight} name={wfName.get(spotlight.workflow_id) ?? "Workflow"} /> : runs.loading ? <Card className="p-5"><LoadingBlock label="Loading runs" rows={4} /></Card> : null}

          {active.length > 1 && (
            <Panel title="Active executions" icon={Activity} description="Queued and running now · refreshes every 5 s" action={<Badge variant="violet">{active.length} active</Badge>}>
              <ul className="flex flex-col divide-y divide-border">
                {active.slice(0, 6).map((r) => (
                  <li key={r.id} className="flex animate-fade-in items-center gap-3 py-2.5">
                    <StatusPill state={runState(r)} />
                    <Link to={`/runs/${r.id}`} className="min-w-0 flex-1 truncate text-sm hover:text-accent-foreground">{wfName.get(r.workflow_id) ?? r.workflow_id}</Link>
                    {(r.attempt_count ?? 0) > 1 && <Badge variant="cyan">attempt {r.attempt_count}</Badge>}
                    <span className="font-mono text-xs text-subtle">{ago(r.started_at ?? r.created_at)}</span>
                  </li>
                ))}
              </ul>
            </Panel>
          )}

          <div className="grid gap-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
            <Panel title="Executions" description={`Completed and not completed per hour, last ${hours} h`}>
              {overview.loading && !o ? <LoadingBlock label="Loading trend" rows={5} /> : trend.length > 1 ? (
                <LineChart caption="Runs per hour" labels={trend.map((t) => new Date(t.hour).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }))}
                           series={[{ name: "Completed", values: trend.map((t) => t.completed), color: SERIES[1] }, { name: "Not completed", values: trend.map((t) => t.not_completed), color: SERIES[2] }]} height={180} />
              ) : <p className="flex flex-1 items-center justify-center py-8 text-center text-sm text-subtle">Runs in this window fall in a single hour, so there is no trend to draw yet.</p>}
            </Panel>
            <Panel title="Outcomes" description="Every run in this window">
              {o ? (
                <div className="flex flex-1 flex-col justify-between gap-4">
                  <Ring caption="Run outcomes in this window" value={success == null ? "—" : `${success.toFixed(0)}%`} label="completed" parts={[
                    { name: "Completed", value: o.runs.completed, color: "hsl(var(--success))" },
                    { name: "Failed", value: o.runs.failed, color: "hsl(var(--destructive))" },
                    { name: "Cancelled", value: o.runs.cancelled, color: "hsl(var(--subtle))" },
                    { name: "Active", value: o.runs.active, color: "hsl(var(--violet))" },
                  ]} />
                  <div className="flex flex-wrap gap-1.5">
                    <Badge variant={o.runs.budget_exceeded ? "warning" : "muted"}>{o.runs.budget_exceeded} stopped by budget</Badge>
                    <Badge variant={o.runs.needs_reconciliation ? "warning" : "muted"}>{o.runs.needs_reconciliation} need reconciliation</Badge>
                    <Badge variant={o.runs.dead_lettered ? "destructive" : "muted"}>{o.runs.dead_lettered} dead-lettered</Badge>
                  </div>
                </div>
              ) : <LoadingBlock label="Loading outcomes" rows={3} />}
            </Panel>
          </div>

          <Panel title="Recent runs" action={<Link to="/runs" className="inline-flex items-center gap-1 text-xs text-accent-foreground hover:underline">All runs <ArrowRight className="size-3" /></Link>}>
            {runs.loading && !runs.data ? <LoadingBlock label="Loading runs" /> : recent.length === 0 ? <p className="py-6 text-center text-sm text-subtle">No runs yet.</p> : (
              <Table>
                <THead><TR><TH>Workflow</TH><TH>Status</TH><TH className="text-right">Latency</TH><TH className="text-right">Cost</TH><TH className="text-right">Started</TH></TR></THead>
                <TBody>
                  {recent.map((r) => (
                    <TR key={r.id}>
                      <TD><Link to={`/runs/${r.id}`} className="hover:text-accent-foreground">{wfName.get(r.workflow_id) ?? <span className="font-mono text-xs">{r.id.slice(0, 8)}</span>}</Link></TD>
                      <TD><StatusPill state={runState(r)} /></TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{ms(r.total_latency_ms)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{formatCost(r.estimated_cost_usd, costKind)}</TD>
                      <TD className="text-right font-mono text-xs text-subtle">{ago(r.created_at)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            )}
          </Panel>
        </div>

        <div className="flex min-w-0 flex-col gap-5">
          <HealthPanel backend={backendStatus} db={dbStatus} infra={infra.data} error={healthError} catalog={catalog} />

          <Panel title="Queue and workers" icon={Gauge} description={isAdmin ? "Platform-wide · admins only" : undefined}>
            {!isAdmin ? (
              <p className="flex items-start gap-2 text-xs leading-relaxed text-muted-foreground"><ShieldAlert className="mt-0.5 size-3.5 shrink-0 text-subtle" />
                Queue depth and worker fleet are platform-wide data, visible to administrators only.</p>
            ) : o?.queue ? (
              <div className="flex flex-col gap-4">
                <dl className="grid grid-cols-3 divide-x divide-border rounded-lg border border-border bg-surface-sunken/60">
                  {[["Queued", o.queue.runs.queued], ["Running", o.queue.runs.running], ["Saturation", o.queue.capacity.saturation == null ? "—" : `${(o.queue.capacity.saturation * 100).toFixed(0)}%`]].map(([l, v]) => (
                    <div key={l} className="flex flex-col gap-0.5 px-3 py-2"><dt className="text-2xs text-subtle">{l}</dt><dd className="font-mono text-md tabular-nums">{v}</dd></div>
                  ))}
                </dl>
                <ul className="flex flex-col gap-1.5">
                  {(o.workers ?? []).length === 0 && <li className="text-xs text-warning">No worker has reported in the last minute.</li>}
                  {(o.workers ?? []).map((w) => (
                    <li key={w.worker_id} className="flex items-center gap-2 text-xs">
                      <StatusDot state={w.seconds_since_seen < 15 ? "completed" : "failed"} />
                      <span className="min-w-0 flex-1 truncate font-mono text-muted-foreground">{w.worker_id}</span>
                      <span className="font-mono text-subtle">{w.max_runs} slots · {Math.round(w.seconds_since_seen)}s</span>
                    </li>
                  ))}
                </ul>
                {o.queue.stream?.dead_letter_length ? <Badge variant="destructive">{o.queue.stream.dead_letter_length} dead-lettered</Badge> : null}
              </div>
            ) : <LoadingBlock label="Loading queue" rows={2} />}
          </Panel>

          <Panel title="Model latency" icon={Cpu} description="Average per call in this window">
            {o && o.providers.length > 0 ? (
              <BarList caption="Model calls by latency" unit="ms" color={SERIES[0]}
                       items={o.providers.slice(0, 5).map((p) => ({ label: p.model, value: Math.round(p.avg_ms), hint: `${p.calls} calls · p95 ${ms(p.p95_ms)} · ${p.tokens.toLocaleString()} tokens` }))} />
            ) : <p className="flex items-center gap-2 text-xs text-subtle"><Cpu className="size-3.5" /> No model calls in this window.</p>}
          </Panel>

          <Panel title="Routing decisions" icon={Boxes} description="Average reward by model and route (evaluated runs)"
                 action={<Link to="/routing" className="text-xs text-accent-foreground hover:underline">Details</Link>}>
            {routed.length > 0 ? (
              <BarList caption="Average routing reward" max={1} color={SERIES[1]}
                       items={routed.slice(0, 5).map((r) => ({ label: `${r.model} · ${r.route_key.split(":").pop()}`, value: Number(r.avg_reward.toFixed(3)), hint: `${r.pulls} pulls · ${r.policy ?? "policy"}` }))} />
            ) : <p className="flex items-start gap-2 text-xs leading-relaxed text-subtle"><Boxes className="mt-0.5 size-3.5 shrink-0" />
              {o && o.routing.length > 0 ? "Routed steps are waiting for an evaluation. Rewards appear once a run is scored." : "No routed steps yet. Use an adaptive model policy on an agent node."}</p>}
          </Panel>

          <Panel title="Recent activity">
            {activity.length === 0 ? <p className="text-xs text-subtle">No activity yet.</p> : (
              <ol className="relative flex flex-col gap-3 border-l border-border pl-4">
                {activity.slice(0, 7).map((a) => (
                  <li key={a.id} className="relative">
                    <StatusDot state={a.st} className="absolute -left-[21px] top-1.5 ring-4 ring-surface" />
                    <Link to={`/runs/${a.id}`} className="text-xs text-foreground hover:text-accent-foreground">{a.text}</Link>
                    <span className="block font-mono text-2xs text-subtle">{ago(a.when)}</span>
                  </li>
                ))}
              </ol>
            )}
          </Panel>
        </div>
      </div>
    </div>
  );
}

function PageTitle({ hours, setHours, onRefresh }: { hours: string; setHours: (h: string) => void; onRefresh: () => void }) {
  const user = getCurrentUser();
  return (
    <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
      <div className="flex flex-col gap-1.5">
        <span className="index-label"><b>Runtime</b><span aria-hidden="true">/</span>Command center</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">{user ? `Welcome back, ${user.name.split(" ")[0]}` : "Dashboard"}</h1>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="segmented" role="group" aria-label="Time window">
          {[["1", "1h"], ["24", "24h"], ["168", "7d"]].map(([id, label]) => (
            <button key={id} type="button" aria-pressed={hours === id} onClick={() => setHours(id)}>{label}</button>
          ))}
        </div>
        <Button variant="secondary" size="sm" onClick={onRefresh} aria-label="Refresh dashboard"><RefreshCw /></Button>
        <Link to="/workflows/new" className="inline-flex h-8 items-center gap-1.5 rounded-md bg-primary bg-[linear-gradient(180deg,hsl(0_0%_100%/0.12),transparent)] px-3 text-sm font-medium text-primary-foreground shadow-e1 hover:bg-primary/90">
          <Plus className="size-4" /> New workflow
        </Link>
      </div>
    </div>
  );
}

/** Services and configured models. Model rows come from GET /models (what the workers will actually call). */
function HealthPanel({ backend, db, infra, error, catalog, wide = false }: {
  backend: string; db: string; infra?: { redis: string; clickhouse: string }; error: string | null;
  catalog: ReturnType<typeof useModelCatalog>; wide?: boolean;
}) {
  const st = (s: string | undefined): ExecState => (s === "online" || s === "ok" ? "completed" : s === "disabled" ? "skipped" : s === "offline" || s === "error" ? "failed" : "queued");
  const label = (s: string | undefined) => (s === "ok" || s === "online" ? "Healthy" : s === "disabled" ? "Disabled" : s === "offline" || s === "error" ? "Unavailable" : "Checking");
  const items = [["API", backend], ["Postgres", db], ["Redis", infra?.redis], ["ClickHouse", infra?.clickhouse]] as const;
  const allOk = items.every(([, s]) => s === "ok" || s === "online");
  const anyDown = items.some(([, s]) => s === "offline" || s === "error");
  const roles = catalog ? (["cheap", "strong", "judge"] as const).filter((r) => catalog.roles[r]) : [];
  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-5 pb-3 pt-4">
        <h2 className="flex items-center gap-2 text-sm font-medium"><Activity className="size-4 text-accent-foreground" aria-hidden="true" />Runtime health</h2>
        <Badge variant={anyDown ? "destructive" : allOk ? "success" : "muted"}>{anyDown ? "Degraded" : allOk ? "Healthy" : "Checking"}</Badge>
      </div>
      <ul className={cn("grid px-5 pb-4", wide ? "gap-x-8 sm:grid-cols-2 lg:grid-cols-4" : "grid-cols-1")}>
        {items.map(([name, s]) => (
          <li key={name} className="flex min-w-0 items-center gap-2.5 border-t border-border py-2 text-xs">
            <StatusDot state={st(s)} />
            <span className="min-w-0 flex-1 truncate text-muted-foreground">{name}</span>
            <span className="shrink-0 text-foreground">{label(s)}</span>
          </li>
        ))}
      </ul>
      {roles.length > 0 && catalog && (
        <div className="border-t border-border bg-surface-sunken/50 px-5 py-3">
          <div className="mb-2 flex items-center justify-between text-2xs text-subtle">
            <span>Models · {catalog.provider_mode === "ollama" ? "local inference" : catalog.provider_mode}</span>
            <Link to="/routing" className="text-accent-foreground hover:underline">Routing</Link>
          </div>
          <ul className="flex flex-col gap-1.5">
            {roles.map((r) => {
              const status = catalog.role_status[r];
              const ok = status === "installed" || status === "available" || status === "ok";
              return (
                <li key={r} className="flex items-center gap-2.5 text-xs">
                  <StatusDot state={ok ? "completed" : status ? "retrying" : "idle"} />
                  <span className="min-w-0 flex-1 truncate font-mono text-foreground">{catalog.roles[r]}</span>
                  <span className="shrink-0 text-subtle">{r === "cheap" ? "light" : r}{status && !ok ? ` · ${status}` : ""}</span>
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {error && <p role="alert" className="border-t border-border px-5 py-2 text-xs text-destructive">{error}</p>}
    </Card>
  );
}
