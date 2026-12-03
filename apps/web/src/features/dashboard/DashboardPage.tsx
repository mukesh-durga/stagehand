import {
  Activity, ArrowRight, Boxes, Cpu, LayoutTemplate, Plus, RefreshCw, ShieldAlert, Sparkles, Workflow as WorkflowIcon,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { BarList, LineChart, SERIES, Sparkline, StackedBar } from "@/components/ui/charts";
import { LoadingBlock, Skeleton } from "@/components/ui/loading";
import { ErrorState, Stat } from "@/components/ui/states";
import { StatusDot, StatusPill, toExecState, type ExecState } from "@/components/ui/status";
import { TBody, TD, TH, THead, TR, Table } from "@/components/ui/table";
import { Tabs } from "@/components/ui/tabs";
import { usePolling } from "@/hooks/usePolling";
import { getOpsOverview, getUsageSummary, listRuns, listWorkflows, serviceHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/auth";
import { useModelCatalog } from "@/hooks/useModelCatalog";
import { cn } from "@/lib/utils";
import { useAppStore } from "@/stores/appStore";
import type { WorkflowRun } from "@/types";

const ms = (v: number | null | undefined) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(v >= 10_000 ? 0 : 1)} s` : `${Math.round(v)} ms`);
const usd = (v: number | null | undefined) => (v == null ? "—" : v === 0 ? "$0" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);
const ago = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
};
const runState = (r: WorkflowRun): ExecState =>
  r.status === "completed" && r.recovered ? "recovered" : r.termination_reason === "budget_exceeded" ? "budget_exceeded" : toExecState(r.status);

function Panel({ title, description, action, children, className }: {
  title: string; description?: string; action?: React.ReactNode; children: React.ReactNode; className?: string;
}) {
  return (
    <Card className={cn("flex flex-col", className)}>
      <CardHeader className="flex-row items-start justify-between gap-3 space-y-0 pb-3">
        <div className="flex flex-col gap-0.5">
          <CardTitle className="text-sm text-foreground">{title}</CardTitle>
          {description && <CardDescription className="text-xs">{description}</CardDescription>}
        </div>
        {action}
      </CardHeader>
      <CardContent className="flex flex-1 flex-col">{children}</CardContent>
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
            <li key={s.title} className="flex flex-col gap-3 rounded-xl border border-border bg-surface-sunken/60 p-4">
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
  const wfName = useMemo(() => new Map((workflows.data ?? []).map((w) => [w.id, w.name])), [workflows.data]);
  const o = overview.data;
  const trend = o?.trend ?? [];
  const totalRuns = o?.runs.total ?? 0;
  const success = o && totalRuns ? (o.runs.completed / totalRuns) * 100 : null;
  const fresh = !runs.loading && !overview.loading && allRuns.length === 0 && (workflows.data?.length ?? 0) === 0;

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
        <HealthRow backend={backendStatus} db={dbStatus} infra={infra.data} error={healthError} />
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-6">
      <PageTitle hours={hours} setHours={setHours} onRefresh={() => { overview.refresh(); runs.refresh(); usage.refresh(); }} />
      {overview.error && <ErrorState title="Could not load runtime metrics" message={overview.error} onRetry={overview.refresh} />}

      <section aria-label="Key metrics" className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        {[
          { label: `Runs · ${hours}h`, value: o ? totalRuns.toLocaleString() : null, spark: trend.map((t) => t.completed + t.not_completed), color: SERIES[0] },
          { label: "Success rate", value: success == null ? (o ? "—" : null) : `${success.toFixed(1)}%`, spark: trend.map((t) => (t.completed + t.not_completed ? (100 * t.completed) / (t.completed + t.not_completed) : 0)), color: SERIES[1], tone: success != null && success < 90 ? "warning" as const : "default" as const },
          { label: "p95 end-to-end", value: o ? ms(o.runs.e2e_p95_ms) : null, hint: o ? `p50 ${ms(o.runs.e2e_p50_ms)}` : undefined },
          { label: "Recovered runs", value: o ? String(o.runs.recovered) : null, hint: "completed after a worker was replaced", tone: "violet" as const },
          costTile(usage.data, catalog?.provider_mode),
        ].map((k) => (
          <Card key={k.label} className="flex flex-col gap-2 p-4">
            {k.value === null ? <><Skeleton className="h-3 w-20" /><Skeleton className="h-7 w-24" /></> : <Stat label={k.label} value={k.value} hint={k.hint} tone={k.tone} />}
            {k.spark && k.spark.length > 1 && <Sparkline label={`${k.label} by hour`} values={k.spark} color={k.color} />}
          </Card>
        ))}
      </section>

      <div className="grid gap-4 xl:grid-cols-3">
        <div className="flex flex-col gap-4 xl:col-span-2">
          <Panel title="Executions" description={`Completed and not completed per hour, last ${hours} h`}>
            {overview.loading && !o ? <LoadingBlock label="Loading trend" rows={5} /> : trend.length > 1 ? (
              <LineChart caption="Runs per hour" labels={trend.map((t) => new Date(t.hour).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }))}
                         series={[{ name: "Completed", values: trend.map((t) => t.completed), color: SERIES[1] }, { name: "Not completed", values: trend.map((t) => t.not_completed), color: SERIES[2] }]} height={190} />
            ) : <p className="py-10 text-center text-sm text-subtle">Not enough runs in this window for a trend.</p>}
          </Panel>

          <Panel title="Active executions" description="Queued and running now · refreshes every 5 s"
                 action={<Badge variant={active.length ? "violet" : "muted"}>{active.length} active</Badge>}>
            {active.length === 0 ? <p className="py-6 text-center text-sm text-subtle">Nothing is running. Start a run from a workflow.</p> : (
              <ul className="flex flex-col divide-y divide-border">
                {active.slice(0, 6).map((r) => (
                  <li key={r.id} className="flex items-center gap-3 py-2.5 animate-fade-in">
                    <StatusPill state={runState(r)} />
                    <Link to={`/runs/${r.id}`} className="min-w-0 flex-1 truncate text-sm hover:text-accent-foreground">{wfName.get(r.workflow_id) ?? r.workflow_id}</Link>
                    {(r.attempt_count ?? 0) > 1 && <Badge variant="cyan">attempt {r.attempt_count}</Badge>}
                    <span className="font-mono text-xs text-subtle">{ago(r.started_at ?? r.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>

          <Panel title="Recent runs" action={<Link to="/runs" className="text-xs text-accent-foreground hover:underline">All runs</Link>}>
            {runs.loading && !runs.data ? <LoadingBlock label="Loading runs" /> : recent.length === 0 ? <p className="py-6 text-center text-sm text-subtle">No runs yet.</p> : (
              <Table>
                <THead><TR><TH>Workflow</TH><TH>Status</TH><TH className="text-right">Latency</TH><TH className="text-right">Cost</TH><TH className="text-right">Started</TH></TR></THead>
                <TBody>
                  {recent.map((r) => (
                    <TR key={r.id}>
                      <TD><Link to={`/runs/${r.id}`} className="hover:text-accent-foreground">{wfName.get(r.workflow_id) ?? <span className="font-mono text-xs">{r.id.slice(0, 8)}</span>}</Link></TD>
                      <TD><StatusPill state={runState(r)} /></TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{ms(r.total_latency_ms)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{usd(r.estimated_cost_usd)}</TD>
                      <TD className="text-right font-mono text-xs text-subtle">{ago(r.created_at)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            )}
          </Panel>
        </div>

        <div className="flex flex-col gap-4">
          <HealthRow backend={backendStatus} db={dbStatus} infra={infra.data} error={healthError} compact />

          <Panel title="Queue and workers" description={isAdmin ? "Platform-wide · admins only" : undefined}>
            {!isAdmin ? (
              <p className="flex items-start gap-2 text-xs text-muted-foreground"><ShieldAlert className="mt-0.5 size-3.5 shrink-0 text-subtle" />
                Queue depth and worker fleet are platform-wide data, visible to administrators only.</p>
            ) : o?.queue ? (
              <div className="flex flex-col gap-4">
                <div className="grid grid-cols-3 gap-3">
                  <Stat label="Queued" value={o.queue.runs.queued} />
                  <Stat label="Running" value={o.queue.runs.running} />
                  <Stat label="Saturation" value={o.queue.capacity.saturation == null ? "—" : `${(o.queue.capacity.saturation * 100).toFixed(0)}%`} />
                </div>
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

          <Panel title="Models" description="Calls and latency in this window">
            {o && o.providers.length > 0 ? (
              <BarList caption="Model calls by latency" unit="ms" color={SERIES[0]}
                       items={o.providers.slice(0, 5).map((p) => ({ label: p.model, value: Math.round(p.avg_ms), hint: `${p.calls} calls · p95 ${ms(p.p95_ms)} · ${p.tokens.toLocaleString()} tokens` }))} />
            ) : <p className="flex items-center gap-2 text-xs text-subtle"><Cpu className="size-3.5" /> No model calls in this window.</p>}
          </Panel>

          <Panel title="Routing performance" description="Average reward by model (evaluated runs)">
            {o && o.routing.length > 0 ? (
              <BarList caption="Average routing reward" max={1} color={SERIES[1]}
                       items={o.routing.slice(0, 5).map((r) => ({ label: `${r.model}`, value: Number(r.avg_reward.toFixed(3)), hint: `${r.pulls} pulls · ${r.policy ?? "policy"} · ${r.route_key.split(":").pop()}` }))} />
            ) : <p className="flex items-center gap-2 text-xs text-subtle"><Boxes className="size-3.5" /> No routed steps yet. Use an adaptive model policy on an agent node.</p>}
          </Panel>

          <Panel title="Outcomes and budgets">
            {o ? (
              <div className="flex flex-col gap-3">
                <StackedBar caption="Run outcomes" parts={[
                  { name: "Completed", value: o.runs.completed, color: SERIES[1] },
                  { name: "Failed", value: o.runs.failed, color: SERIES[3] },
                  { name: "Cancelled", value: o.runs.cancelled, color: "#71717a" },
                  { name: "Active", value: o.runs.active, color: SERIES[0] },
                ]} />
                <div className="flex flex-wrap gap-2">
                  <Badge variant={o.runs.budget_exceeded ? "warning" : "muted"}>{o.runs.budget_exceeded} stopped by budget</Badge>
                  <Badge variant={o.runs.needs_reconciliation ? "warning" : "muted"}>{o.runs.needs_reconciliation} need reconciliation</Badge>
                  <Badge variant={o.runs.dead_lettered ? "destructive" : "muted"}>{o.runs.dead_lettered} dead-lettered</Badge>
                </div>
              </div>
            ) : <LoadingBlock label="Loading outcomes" rows={2} />}
          </Panel>

          <Panel title="Recent activity">
            {activity.length === 0 ? <p className="text-xs text-subtle">No activity yet.</p> : (
              <ol className="relative flex flex-col gap-3 border-l border-border pl-4">
                {activity.slice(0, 8).map((a) => (
                  <li key={a.id} className="relative">
                    <StatusDot state={a.st} className="absolute -left-[21px] top-1.5" />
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
      <div className="flex flex-col gap-1">
        <span className="eyebrow">Runtime command center</span>
        <h1 className="text-2xl font-semibold tracking-tight">{user ? `Welcome back, ${user.name.split(" ")[0]}` : "Dashboard"}</h1>
      </div>
      <div className="flex items-center gap-2">
        <Tabs label="Time window" value={hours} onChange={setHours} className="border-0"
              tabs={[{ id: "1", label: "1h" }, { id: "24", label: "24h" }, { id: "168", label: "7d" }]} />
        <Button variant="secondary" size="sm" onClick={onRefresh} aria-label="Refresh dashboard"><RefreshCw /></Button>
        <Link to="/workflows/new" className="inline-flex h-8 items-center gap-1.5 rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90">
          <Plus className="size-4" /> New workflow
        </Link>
      </div>
    </div>
  );
}

function HealthRow({ backend, db, infra, error, compact = false }: {
  backend: string; db: string; infra?: { redis: string; clickhouse: string }; error: string | null; compact?: boolean;
}) {
  const st = (s: string | undefined): ExecState => (s === "online" || s === "ok" ? "completed" : s === "disabled" ? "skipped" : s === "offline" || s === "error" ? "failed" : "queued");
  const label = (s: string | undefined) => (s === "ok" || s === "online" ? "Healthy" : s === "disabled" ? "Disabled" : s === "offline" || s === "error" ? "Unavailable" : "Checking");
  const items = [["API", backend], ["Postgres", db], ["Redis", infra?.redis], ["ClickHouse", infra?.clickhouse]] as const;
  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-medium">Runtime health</h2>
        <span className="font-mono text-2xs text-subtle">live</span>
      </div>
      <ul className={cn("grid gap-2", compact ? "grid-cols-[repeat(auto-fill,minmax(11rem,1fr))]" : "grid-cols-2 md:grid-cols-4")}>
        {items.map(([name, s]) => (
          <li key={name} className="flex min-w-0 items-center gap-2 rounded-lg border border-border bg-surface-sunken/60 px-3 py-2">
            <StatusDot state={st(s)} />
            <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{name}</span>
            <span className="shrink-0 text-xs text-foreground">{label(s)}</span>
          </li>
        ))}
      </ul>
      {error && <p role="alert" className="mt-2 text-xs text-destructive">{error}</p>}
    </Card>
  );
}
