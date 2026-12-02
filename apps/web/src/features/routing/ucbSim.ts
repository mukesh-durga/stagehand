/**
 * In-browser UCB explainer (Phase 34). A SIMULATION, not a measurement.
 *
 * It replays the core of the decision the worker makes (worker/ai/routing.py),
 * without pending-awareness or the outage cool-down:
 *
 *   UCB(model) = mean_reward(model) + c * sqrt(ln(N) / n(model))
 *
 * where N and n count rewarded decisions, either all of them (UCB1) or only
 * the last W (sliding window). A model with no observation is tried first.
 *
 * Outcomes come from the "matched" workload in evals/routing_sim.py, which
 * mirrors the online experiment: easy tasks then hard tasks. Per step, quality
 * is a Bernoulli draw with the workload's mean, and latency is fixed per model.
 * The reward is the production formula. Tokens are held constant, so the token
 * term adds the same amount to both models.
 */

import { EVIDENCE } from "./evidence";

export type Arm = "cheap" | "strong";
export const ARMS: Arm[] = ["cheap", "strong"];

export interface SimConfig {
  steps: number;
  /** Step at which the workload switches from easy to hard tasks. */
  shiftAt: number;
  c: number;
  /** null = UCB1 over all history; a number = sliding window of that many decisions. */
  window: number | null;
  seed: number;
}

export interface ArmView { mean: number | null; n: number; bonus: number | null; score: number | null }

export interface SimStep {
  t: number;
  phase: "easy" | "hard";
  chosen: Arm;
  /** Picked although the other arm had the higher mean (or no data yet). */
  exploratory: boolean;
  reward: number;
  /** Expected reward of the arm that is best in this phase, minus the chosen arm's. */
  regret: number;
  arms: Record<Arm, ArmView>;
}

const TOKEN_TERM = 0.1 * (1 - 100 / 1000);

/** Deterministic PRNG (mulberry32) so a seed always draws the same outcomes. */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const W = EVIDENCE.sim.matched;

export function expectedReward(phase: "easy" | "hard", arm: Arm): number {
  const q = W[phase].quality[arm];
  const lat = W[phase].latency_ms[arm];
  return 0.7 * q + 0.2 * (1 - lat / 8000) + TOKEN_TERM;
}

export function simulate(cfg: SimConfig): SimStep[] {
  const rand = rng(cfg.seed);
  const history: { arm: Arm; reward: number }[] = [];
  const out: SimStep[] = [];
  for (let t = 0; t < cfg.steps; t++) {
    const phase = t < cfg.shiftAt ? "easy" : "hard";
    const seen = cfg.window == null ? history : history.slice(-cfg.window);
    const N = seen.length;
    const arms = {} as Record<Arm, ArmView>;
    for (const arm of ARMS) {
      const mine = seen.filter((h) => h.arm === arm);
      const n = mine.length;
      const mean = n ? mine.reduce((a, h) => a + h.reward, 0) / n : null;
      const bonus = n && N > 0 ? cfg.c * Math.sqrt(Math.log(N) / n) : null;
      arms[arm] = { mean, n, bonus, score: mean == null ? null : mean + (bonus ?? 0) };
    }
    // Untried arm first (in fixed order), else the highest score; ties go to the cheaper arm.
    const untried = ARMS.find((a) => arms[a].n === 0);
    const chosen: Arm = untried ?? ((arms.strong.score ?? 0) > (arms.cheap.score ?? 0) ? "strong" : "cheap");
    const greedy: Arm | null = arms.cheap.mean == null || arms.strong.mean == null
      ? null
      : arms.strong.mean > arms.cheap.mean ? "strong" : "cheap";
    const success = rand() < W[phase].quality[chosen];
    const reward = 0.7 * (success ? 1 : 0) + 0.2 * (1 - W[phase].latency_ms[chosen] / 8000) + TOKEN_TERM;
    const best = Math.max(expectedReward(phase, "cheap"), expectedReward(phase, "strong"));
    out.push({
      t, phase, chosen, exploratory: greedy == null || chosen !== greedy, reward,
      regret: best - expectedReward(phase, chosen), arms,
    });
    history.push({ arm: chosen, reward });
  }
  return out;
}

/** Steps after the shift until the strong model holds the majority of a 10-step window. */
export function adaptationSteps(steps: SimStep[], shiftAt: number): number | null {
  for (let t = shiftAt; t + 10 <= steps.length; t++) {
    const strong = steps.slice(t, t + 10).filter((s) => s.chosen === "strong").length;
    if (strong >= 6) return t - shiftAt;
  }
  return null;
}

export function cumulative(values: number[]): number[] {
  let acc = 0;
  return values.map((v) => (acc += v));
}
