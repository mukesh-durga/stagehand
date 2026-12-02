import { Dices } from "lucide-react";
import { useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Legend, LineChart, SERIES } from "@/components/ui/charts";
import { cn } from "@/lib/utils";

import { adaptationSteps, ARMS, cumulative, simulate, type Arm } from "./ucbSim";

const STEPS = 120;
const SHIFT = 60;
const WINDOW = 20;
const ARM_COLOR: Record<Arm, string> = { strong: SERIES[0], cheap: SERIES[1] };
const ARM_LABEL: Record<Arm, string> = { cheap: "lightweight", strong: "strong" };

/**
 * Step through UCB decisions on a workload that changes halfway. Shows, for
 * any step, each model's mean reward and exploration bonus, and why the
 * higher sum won; and how a sliding window adapts after the shift.
 */
export function UcbExplainer({ defaultC }: { defaultC: number }) {
  const [c, setC] = useState(defaultC);
  const [windowed, setWindowed] = useState(false);
  const [seed, setSeed] = useState(7);
  const [t, setT] = useState(SHIFT + 4);

  const cfg = { steps: STEPS, shiftAt: SHIFT, c, seed };
  const ucb1 = useMemo(() => simulate({ ...cfg, window: null }), [c, seed]); // eslint-disable-line react-hooks/exhaustive-deps
  const sw = useMemo(() => simulate({ ...cfg, window: WINDOW }), [c, seed]); // eslint-disable-line react-hooks/exhaustive-deps
  const steps = windowed ? sw : ucb1;
  const step = steps[Math.min(t, STEPS - 1)];

  const regret = useMemo(() => ({
    ucb1: cumulative(ucb1.map((s) => s.regret)),
    sw: cumulative(sw.map((s) => s.regret)),
  }), [ucb1, sw]);
  const adapt = { ucb1: adaptationSteps(ucb1, SHIFT), sw: adaptationSteps(sw, SHIFT) };
  const explored = steps.filter((s) => s.exploratory).length;
  const maxScore = Math.max(1, ...ARMS.map((a) => step.arms[a].score ?? 0));

  return (
    <Card data-testid="ucb-explainer">
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>How UCB chooses a model</CardTitle>
          <Badge variant="warning">simulation, not measured</Badge>
        </div>
        <CardDescription>
          The production formula, UCB = mean reward + c·√(ln N / n), replayed in your browser on the matched workload from{" "}
          <code className="font-mono text-2xs">evals/routing_sim.py</code>: {SHIFT} easy tasks (the lightweight model is slightly better), then hard
          ones (the strong model is much better). Quality outcomes are random draws from the measured means, so a different seed gives a different run.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {/* Controls */}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3 text-sm">
          <div role="radiogroup" aria-label="Policy" className="inline-flex rounded-lg border border-border p-0.5">
            {[["UCB1", false], [`Sliding window W=${WINDOW}`, true]].map(([label, w]) => (
              <button
                key={String(label)}
                type="button"
                role="radio"
                aria-checked={windowed === w}
                onClick={() => setWindowed(w as boolean)}
                className={cn("rounded-md px-2.5 py-1 text-xs transition-colors", windowed === w ? "bg-surface-raised text-foreground" : "text-muted-foreground hover:text-foreground")}
              >
                {label as string}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            exploration c
            <input type="range" min={0.1} max={1.5} step={0.1} value={c} onChange={(e) => setC(Number(e.target.value))} className="w-28 accent-violet-500" />
            <span className="w-7 font-mono text-foreground">{c.toFixed(1)}</span>
          </label>
          <Button size="sm" variant="ghost" onClick={() => setSeed((s) => (s * 48271) % 2147483647)}>
            <Dices className="size-3.5" /> New seed
          </Button>
          <span className="font-mono text-2xs text-subtle">seed {seed}</span>
        </div>

        {/* Decision strip */}
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between text-2xs text-subtle">
            <span>Decision per step ({explored} exploratory: picked although the other model had the higher mean)</span>
            <Legend series={ARMS.map((a) => ({ name: ARM_LABEL[a], color: ARM_COLOR[a] }))} />
          </div>
          <svg viewBox={`0 0 ${STEPS * 6} 34`} className="h-10 w-full" role="img" aria-label={`Model chosen at each of ${STEPS} steps`}>
            {steps.map((s) => (
              <rect
                key={s.t}
                x={s.t * 6}
                y={s.exploratory ? 12 : 4}
                width={4}
                height={s.exploratory ? 14 : 22}
                rx={1}
                fill={ARM_COLOR[s.chosen]}
                opacity={s.exploratory ? 0.55 : 1}
                className="cursor-pointer"
                onClick={() => setT(s.t)}
              />
            ))}
            <line x1={SHIFT * 6 - 1} x2={SHIFT * 6 - 1} y1={0} y2={34} stroke="hsl(var(--warning))" strokeWidth={1.5} strokeDasharray="3 2" />
            <rect x={step.t * 6 - 1} y={0} width={6} height={30} fill="none" stroke="hsl(var(--foreground))" strokeWidth={1} rx={1.5} />
          </svg>
          <div className="flex justify-between text-2xs text-subtle">
            <span>step 1 · easy tasks</span>
            <span className="text-warning">workload shift at step {SHIFT + 1}</span>
            <span>hard tasks · step {STEPS}</span>
          </div>
        </div>

        {/* Step inspector */}
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_1.2fr]">
          <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface-sunken p-4">
            <label className="flex items-center gap-3 text-xs text-muted-foreground">
              step
              <input type="range" min={0} max={STEPS - 1} value={step.t} onChange={(e) => setT(Number(e.target.value))} className="flex-1 accent-violet-500" aria-label="Inspect step" />
              <span className="w-8 text-right font-mono text-foreground">{step.t + 1}</span>
            </label>
            {ARMS.map((a) => {
              const v = step.arms[a];
              return (
                <div key={a} className="flex flex-col gap-1">
                  <div className="flex items-baseline justify-between text-xs">
                    <span className={cn("flex items-center gap-1.5", step.chosen === a ? "font-medium text-foreground" : "text-muted-foreground")}>
                      <span className="size-2 rounded-sm" style={{ backgroundColor: ARM_COLOR[a] }} />
                      {ARM_LABEL[a]} {step.chosen === a && <Badge variant="violet">chosen</Badge>}
                    </span>
                    <span className="font-mono text-2xs text-subtle">
                      {v.n === 0 ? "no data yet" : `mean ${v.mean!.toFixed(3)} + bonus ${v.bonus!.toFixed(3)} = ${v.score!.toFixed(3)} · n=${v.n}`}
                    </span>
                  </div>
                  <div className="flex h-2.5 gap-0.5 overflow-hidden rounded-sm bg-surface-raised">
                    {v.n > 0 && (
                      <>
                        <span className="h-full rounded-l-sm" style={{ width: `${(v.mean! / maxScore) * 100}%`, backgroundColor: ARM_COLOR[a] }} />
                        <span className="h-full rounded-r-sm opacity-40" style={{ width: `${(v.bonus! / maxScore) * 100}%`, backgroundColor: ARM_COLOR[a] }} />
                      </>
                    )}
                  </div>
                </div>
              );
            })}
            <p className="text-xs leading-relaxed text-muted-foreground">
              {step.arms.cheap.n === 0 || step.arms.strong.n === 0
                ? "A model with no reward yet is tried first, so both get one observation."
                : `The ${ARM_LABEL[step.chosen]} model had the higher sum. `
                  + (step.exploratory
                    ? "Its mean was lower: the exploration bonus (fewer observations) tipped it. This is exploration."
                    : "It also had the higher mean, so this is exploitation.")}
              {" "}Task phase: <span className="text-foreground">{step.phase}</span>; regret this step {step.regret.toFixed(3)}.
            </p>
          </div>

          <div className="flex flex-col gap-2">
            <LineChart
              caption="Cumulative regret (expected reward lost against the best model for each phase)"
              labels={ucb1.map((s) => String(s.t + 1))}
              series={[
                { name: "UCB1", values: regret.ucb1, color: SERIES[2] },
                { name: `Sliding window W=${WINDOW}`, values: regret.sw, color: SERIES[4] },
              ]}
              height={170}
              area={false}
            />
            <Legend series={[{ name: "UCB1", color: SERIES[2] }, { name: `Sliding window W=${WINDOW}`, color: SERIES[4] }]} />
            <p className="text-xs leading-relaxed text-muted-foreground">
              After the shift, UCB1 needed {adapt.ucb1 ?? "more than the remaining"} steps to move most decisions to the strong model; the sliding window
              needed {adapt.sw ?? "more than the remaining"}. Its old easy-task rewards drop out of the window, so it adapts sooner. The online experiment
              measured the same direction (12.3 vs 14.3 steps). It also measured that neither learner beat always-strong on reward.
            </p>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
