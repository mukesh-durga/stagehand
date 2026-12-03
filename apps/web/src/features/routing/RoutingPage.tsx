import { AlertCircle, CheckCircle2, CircleDashed, CircleSlash, Cpu, Info, Loader2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { BarList, ScatterChart, SERIES } from "@/components/ui/charts";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { Tabs, tabPanelProps } from "@/components/ui/tabs";
import { ApiError, getModelCatalog, getRoutingStats } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { ModelCatalog, RoutingStat } from "@/types";

import { EVIDENCE } from "./evidence";
import { UcbExplainer } from "./UcbExplainer";
import { usd } from "@/lib/format";

const PROVIDER_NAMES: Record<string, string> = { ollama: "Ollama", openai: "OpenAI", anthropic: "Anthropic", mock: "Mock provider" };
const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);
const msf = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v).toLocaleString()} ms`);

const ON = EVIDENCE.online;
const OFF = EVIDENCE.offline;
const onBy = Object.fromEntries(ON.rows.map((r) => [r.key, r]));
const offBy = Object.fromEntries(OFF.rows.map((r) => [r.key, r]));
const learners = ON.rows.filter((r) => r.family !== "baseline" && r.family !== "rule");
const bestLearner = [...learners].sort((a, b) => b.reward - a.reward)[0];
const strong = onBy["always_strong"];
const latencyCut = 1 - bestLearner.latencyMs! / strong.latencyMs!;
const offStrong = offBy["always_strong"];
const offDefault = offBy["ucb1_c0.5"];

/** The headline results, stated the way they were measured. */
function Findings() {
  return (
    <Card variant="accent" className="p-5" data-testid="routing-findings">
      <div className="flex items-start gap-3">
        <Info className="mt-0.5 size-4 shrink-0 text-accent-foreground" />
        <div className="flex flex-col gap-2 text-sm leading-relaxed">
          <p className="font-medium text-foreground">
            Online, with real local inference, no learning policy beat always-strong on reward.
          </p>
          <ul className="flex list-disc flex-col gap-1 pl-4 text-muted-foreground marker:text-subtle">
            <li>
              Always-strong earned <span className="font-mono text-foreground">{strong.reward.toFixed(3)}</span>; the best learner ({bestLearner.label}) earned{" "}
              <span className="font-mono text-foreground">{bestLearner.reward.toFixed(3)}</span> (range {bestLearner.rewardMin.toFixed(3)}–{bestLearner.rewardMax.toFixed(3)} over {ON.seeds} seeds);
              the default UCB1 c=0.5 earned <span className="font-mono text-foreground">{onBy["ucb1_c0.5"].reward.toFixed(3)}</span>.
            </li>
            <li>
              What the learners bought instead was latency: {bestLearner.label} averaged {msf(bestLearner.latencyMs)} against {msf(strong.latencyMs)} ({pct(latencyCut)} lower), at lower quality ({bestLearner.quality.toFixed(3)} vs {strong.quality.toFixed(3)}).
            </li>
            <li>
              Offline replay of logged outcomes (held-out n={OFF.n}, {OFF.orderings} orderings): UCB1 c=0.5 reached {pct(offDefault.quality / offStrong.quality)} of always-strong quality at{" "}
              {pct(1 - offDefault.latencyMs! / offStrong.latencyMs!)} lower latency, and its reward was still lower ({offDefault.reward.toFixed(3)} vs {offStrong.reward.toFixed(3)}).
            </li>
          </ul>
          <p className="text-xs text-subtle">
            Sources: <code className="break-all font-mono">apps/worker/evals/results/online_routing.json</code> ({ON.models.cheap} vs {ON.models.strong} on Ollama, {ON.steps} steps) and{" "}
            <code className="break-all font-mono">routing_experiment.json</code>. Discussion and caveats: <code className="break-all font-mono">docs/routing.md</code>.
          </p>
        </div>
      </div>
    </Card>
  );
}

function ProvidersCard({ catalog, error }: { catalog: ModelCatalog | null; error: string | null }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Providers and models</CardTitle>
        <CardDescription>
          Local inference runs on Ollama; remote providers are optional and never probed (a probe would be a paid call). Keys are reported only as set or not set.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {error ? (
          <p className="text-sm text-subtle">{error}</p>
        ) : !catalog ? (
          <div className="flex items-center gap-2 text-sm text-subtle"><Loader2 className="size-4 animate-spin" /> Checking providers…</div>
        ) : (
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-[1.3fr_1fr]">
            <ul className="flex flex-col divide-y divide-border">
              {catalog.providers.map((p) => {
                const Icon = p.available === true ? CheckCircle2 : p.available === false ? CircleSlash : CircleDashed;
                return (
                  <li key={p.name} className="flex items-start gap-3 py-2.5 first:pt-0">
                    <Icon className={cn("mt-0.5 size-4 shrink-0", p.available === true ? "text-success" : p.available === false ? "text-destructive" : "text-subtle")} />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span className="font-medium">{PROVIDER_NAMES[p.name] ?? p.name}</span>
                        <Badge variant="outline">{p.kind}</Badge>
                        {p.kind === "remote" && <Badge variant={p.configured ? "info" : "muted"}>{p.configured ? "key set" : "not configured"}</Badge>}
                      </div>
                      <p className="text-xs text-subtle">{p.detail}</p>
                      {p.models.length > 0 && (
                        <div className="mt-1.5 flex flex-wrap gap-1">
                          {p.models.slice(0, 8).map((m) => <code key={m} className="rounded bg-surface-raised px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">{m}</code>)}
                          {p.models.length > 8 && <span className="text-2xs text-subtle">+{p.models.length - 8} more</span>}
                        </div>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
            <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface-sunken p-4">
              <span className="eyebrow">Configured roles</span>
              {(["cheap", "strong", "eval", "judge"] as const).map((role) => (
                <div key={role} className="flex items-center justify-between gap-3 text-xs">
                  <span className="text-muted-foreground">{role === "cheap" ? "lightweight" : role}</span>
                  <span className="flex items-center gap-2">
                    <code className="font-mono text-foreground">{catalog.roles[role] ?? "—"}</code>
                    {catalog.role_status[role] && (
                      <span className={catalog.role_status[role] === "installed" ? "text-success" : "text-subtle"}>{catalog.role_status[role]}</span>
                    )}
                  </span>
                </div>
              ))}
              <div className="mt-1 flex items-center justify-between border-t border-border pt-3 text-xs">
                <span className="text-muted-foreground">default policy</span>
                <code className="font-mono text-foreground">{catalog.routing_policy} · c={catalog.ucb_exploration_weight}</code>
              </div>
              <div className="flex items-center justify-between text-xs">
                <span className="text-muted-foreground">provider mode</span>
                <code className="font-mono text-foreground">{catalog.provider_mode}</code>
              </div>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function ExperimentsCard() {
  const [tab, setTab] = useState<"online" | "offline">("online");
  const onRows = [...ON.rows].sort((a, b) => b.reward - a.reward);
  const offRows = [...OFF.rows].sort((a, b) => b.reward - a.reward);
  const shown = tab === "online" ? onRows : offRows;
  const strong = shown.find((r) => r.key === "always_strong");
  // Rows are sorted by reward, so the first learner is the best one.
  const bestLearner = shown.find((r) => r.family !== "baseline" && r.family !== "rule");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Policy comparison</CardTitle>
        <CardDescription>Measured results for every routing policy, sorted by reward (0.7 quality + 0.2 latency + 0.1 resource).</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <Tabs label="Experiment" idBase="routing-experiment" value={tab} onChange={(v) => setTab(v as "online" | "offline")}
              tabs={[{ id: "online", label: "Online · real inference" }, { id: "offline", label: "Offline · logged replay" }]} />
        <div className="grid grid-cols-1 gap-6 rounded-xl border border-border bg-surface-sunken/50 p-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
          <ScatterChart
            caption={`Quality against latency per routing policy (${tab === "online" ? "online" : "offline replay"})`}
            xLabel="mean latency" xUnit="ms" yLabel="quality" better="top-left" height={250}
            groups={[
              { name: "Fixed or rule baseline", color: "hsl(var(--muted-foreground))", shape: "diamond" },
              { name: "Learning policy", color: SERIES[0], shape: "circle" },
            ]}
            points={(tab === "online" ? onRows : offRows).map((r) => ({
              label: r.label, x: r.latencyMs, y: r.quality,
              group: r.family === "baseline" || r.family === "rule" ? "Fixed or rule baseline" : "Learning policy",
              note: `reward ${r.reward.toFixed(3)}`,
              pinned: r.key === "always_strong" || r.key === "always_cheap" || r.key === bestLearner?.key,
            }))}
          />
          <div className="flex flex-col justify-center gap-3 text-sm">
            <p className="index-label"><b>How to read this</b></p>
            <p className="leading-relaxed text-muted-foreground">
              Each point is one policy. Up is higher quality, left is faster. A learning policy earns its place only if it sits up and to the left of the line between the two fixed choices.
            </p>
            {bestLearner && strong && (
              <p className="leading-relaxed text-muted-foreground">
                The best learning policy {tab === "online" ? "online" : "in the replay"}, <span className="text-foreground">{bestLearner.label}</span>, was{" "}
                {bestLearner.latencyMs < strong.latencyMs ? "faster" : "slower"} than always-strong ({msf(bestLearner.latencyMs)} against {msf(strong.latencyMs)}) and{" "}
                {bestLearner.quality < strong.quality ? "lower" : "higher"} in quality ({bestLearner.quality.toFixed(3)} against {strong.quality.toFixed(3)}).
                Its reward was <span className="text-foreground">{bestLearner.reward < strong.reward ? "lower" : "higher"}</span>: {bestLearner.reward.toFixed(3)} against {strong.reward.toFixed(3)}.
              </p>
            )}
          </div>
        </div>
        <div {...tabPanelProps("routing-experiment", tab)} className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]">
          <BarList
            caption={tab === "online" ? "Mean reward per policy (online)" : "Mean reward per policy (offline replay)"}
            max={1}
            color={SERIES[0]}
            items={(tab === "online" ? onRows : offRows).map((r) => ({
              label: r.label,
              value: r.reward,
              hint: r.key === "always_strong" ? "baseline · highest" : r.family === "baseline" || r.family === "rule" ? "baseline" : "learner",
            }))}
          />
          <div className="min-w-0 overflow-x-auto" tabIndex={0}>
            {tab === "online" ? (
              <Table>
                <THead><TR><TH>Policy</TH><TH className="text-right">Reward</TH><TH className="text-right">Quality</TH><TH className="text-right">Latency</TH><TH className="text-right">Strong share easy / hard</TH><TH className="text-right">Regret</TH><TH className="text-right">Adapt</TH></TR></THead>
                <TBody>
                  {onRows.map((r) => (
                    <TR key={r.key} className={cn(r.key === "always_strong" && "bg-success/5")}>
                      <TD className="text-xs">{r.label}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">
                        {r.reward.toFixed(3)}
                        {r.runs > 1 && <span className="block text-2xs text-subtle">{r.rewardMin.toFixed(3)}–{r.rewardMax.toFixed(3)}</span>}
                      </TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{r.quality.toFixed(3)}</TD>
                      <TD className="whitespace-nowrap text-right font-mono text-xs tabular-nums">{msf(r.latencyMs)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{pct(r.strongEasy)} / {pct(r.strongHard)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{r.regret.toFixed(1)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{r.adaptSteps == null ? "—" : r.adaptSteps}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            ) : (
              <Table>
                <THead><TR><TH>Policy</TH><TH className="text-right">Reward ± sd</TH><TH className="text-right">Quality</TH><TH className="text-right">Latency</TH><TH className="text-right">Strong share</TH></TR></THead>
                <TBody>
                  {offRows.map((r) => (
                    <TR key={r.key} className={cn(r.key === "always_strong" && "bg-success/5")}>
                      <TD className="text-xs">{r.label}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{r.reward.toFixed(3)}{r.rewardSd ? <span className="text-subtle"> ±{r.rewardSd.toFixed(3)}</span> : null}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{r.quality.toFixed(3)}</TD>
                      <TD className="whitespace-nowrap text-right font-mono text-xs tabular-nums">{msf(r.latencyMs)}</TD>
                      <TD className="text-right font-mono text-xs tabular-nums">{pct(r.strongShare)}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            )}
            <p className="mt-2 text-2xs leading-relaxed text-subtle">
              {tab === "online"
                ? `${ON.steps} agent steps, ${ON.easy.join(", ")} then ${ON.hard.join(", ")}. Learners ran ${ON.seeds} seeds (range shown); baselines ran once. Regret is against the better baseline per task. "Adapt" is steps after the shift until the strong model held the majority.`
                : `Held-out tasks replayed through the production policy and store with logged real outcomes. An oracle that knew each task's better model would have earned ${OFF.oracle.reward.toFixed(3)}.`}
            </p>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

/** Live store: per route key, the UCB score each model would get now. */
function LiveScores({ stats, c }: { stats: RoutingStat[]; c: number }) {
  const groups = useMemo(() => {
    const by = new Map<string, RoutingStat[]>();
    for (const s of stats) by.set(s.route_key, [...(by.get(s.route_key) ?? []), s]);
    return [...by.entries()].slice(0, 6);
  }, [stats]);
  const distribution = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of stats) m.set(s.model_name, (m.get(s.model_name) ?? 0) + s.pulls);
    return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([label, value]) => ({ label, value, hint: `${value} rewarded decisions` }));
  }, [stats]);

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_1.6fr]">
      <Card>
        <CardHeader>
          <CardTitle>Model selection</CardTitle>
          <CardDescription>Rewarded decisions per model across your workflows.</CardDescription>
        </CardHeader>
        <CardContent><BarList caption="Rewarded decisions per model" items={distribution} color={SERIES[1]} /></CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Current UCB scores</CardTitle>
          <CardDescription>
            Per route key with c={c}: the solid part is the mean reward (exploitation), the faded part is the exploration bonus. The next decision goes to the higher total.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {groups.map(([key, rows]) => {
            const N = rows.reduce((a, r) => a + r.pulls, 0);
            const scored = rows.map((r) => {
              const bonus = r.pulls > 0 && N > 1 ? c * Math.sqrt(Math.log(N) / r.pulls) : null;
              return { r, bonus, score: r.pulls > 0 ? r.average_reward + (bonus ?? 0) : null };
            });
            const max = Math.max(1, ...scored.map((s) => s.score ?? 0));
            const top = scored.filter((s) => s.score != null).sort((a, b) => b.score! - a.score!)[0];
            return (
              <div key={key} className="flex flex-col gap-1.5">
                <span className="truncate font-mono text-2xs text-subtle" title={key}>{key}</span>
                {scored.map(({ r, bonus, score }, i) => (
                  <div key={r.id} className="grid grid-cols-[minmax(0,140px)_1fr_auto] items-center gap-2 text-xs">
                    <span className={cn("truncate font-mono", top?.r.id === r.id ? "text-foreground" : "text-muted-foreground")}>{r.model_name}</span>
                    <div className="flex h-2 gap-0.5 overflow-hidden rounded-sm bg-surface-raised">
                      {score != null && (
                        <>
                          <span style={{ width: `${(r.average_reward / max) * 100}%`, backgroundColor: SERIES[i % 2 === 0 ? 0 : 1] }} />
                          {bonus != null && <span className="opacity-40" style={{ width: `${(bonus / max) * 100}%`, backgroundColor: SERIES[i % 2 === 0 ? 0 : 1] }} />}
                        </>
                      )}
                    </div>
                    <span className="font-mono text-2xs tabular-nums text-subtle">
                      {score == null ? "untried" : `${r.average_reward.toFixed(3)}${bonus != null ? ` + ${bonus.toFixed(3)}` : ""} · n=${r.pulls}`}
                    </span>
                  </div>
                ))}
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}

export function RoutingPage() {
  const [stats, setStats] = useState<RoutingStat[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setStats(await getRoutingStats());
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 0
          ? "Cannot reach the backend API."
          : "Failed to load routing stats.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    getModelCatalog().then(setCatalog).catch(() => setCatalogError("Could not load the model catalog."));
  }, [load]);

  const c = catalog?.ucb_exploration_weight ?? 0.5;

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-6">
      <div className="flex flex-col gap-1">
        <span className="index-label"><Cpu className="size-3 text-accent-foreground" /><b>Observe</b><span aria-hidden="true">/</span>Model intelligence</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Adaptive routing</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Agent steps with an adaptive policy choose between a lightweight and a strong model with UCB, balancing exploration and exploitation.
          Rewards arrive when a run is evaluated. Below: what is available here, what was measured, and how a decision is made.
        </p>
      </div>

      <Findings />

      <ProvidersCard catalog={catalog} error={catalogError} />

      <ExperimentsCard />

      <UcbExplainer defaultC={c} />

      <div className="flex flex-col gap-3">
        <h2 className="eyebrow">Your routing store</h2>
        {error && (
          <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
            <AlertCircle className="h-4 w-4" />
            {error}
          </div>
        )}

        {loading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading routing stats…
          </div>
        ) : stats.length === 0 && !error ? (
          <Card>
            <CardHeader>
              <CardTitle>No routing stats yet</CardTitle>
            </CardHeader>
            <CardContent className="text-sm text-muted-foreground">
              Run a workflow whose Agent node uses <code>adaptive</code> model policy, then
              run an eval on that run to populate routing statistics.
            </CardContent>
          </Card>
        ) : (
          <>
            <LiveScores stats={stats} c={c} />
            <Card>
              <CardHeader>
                <CardTitle>Routing stats ({stats.length})</CardTitle>
              </CardHeader>
              <CardContent className="overflow-auto p-0" tabIndex={0}>
                <Table>
                  <THead>
                    <TR>
                      <TH>route key</TH><TH>node</TH><TH>policy</TH><TH>model</TH><TH className="text-right">observed</TH><TH className="text-right">pending</TH>
                      <TH className="text-right">failed / unavail.</TH><TH className="text-right">avg reward</TH><TH className="text-right">avg latency</TH>
                      <TH className="text-right">avg cost</TH><TH className="text-right">avg quality</TH>
                    </TR>
                  </THead>
                  <TBody className="font-mono text-xs">
                    {stats.map((s) => (
                      <TR key={s.id}>
                        <TD className="max-w-[180px] truncate text-subtle" title={s.route_key}>{s.route_key}</TD>
                        <TD>{s.node_id ?? "—"}</TD>
                        <TD>{s.policy ?? "ucb1"}</TD>
                        <TD className="text-accent-foreground">{s.model_name}</TD>
                        <TD className="text-right tabular-nums">{s.pulls}</TD>
                        <TD className="text-right tabular-nums">{s.pending ?? 0}</TD>
                        <TD className="text-right tabular-nums">{s.failures ?? 0} / {s.unavailable ?? 0}</TD>
                        <TD className="text-right tabular-nums">{s.average_reward.toFixed(3)}</TD>
                        <TD className="text-right tabular-nums">{Math.round(s.average_latency_ms)} ms</TD>
                        <TD className="text-right tabular-nums">{usd(s.average_cost_usd)}</TD>
                        <TD className="text-right tabular-nums">{s.average_quality_score.toFixed(3)}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </CardContent>
            </Card>
          </>
        )}
      </div>
    </div>
  );
}
