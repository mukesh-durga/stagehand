import { describe, expect, it } from "vitest";

import { adaptationSteps, cumulative, expectedReward, simulate } from "./ucbSim";

const base = { steps: 120, shiftAt: 60, c: 0.5, window: null as number | null, seed: 7 };

describe("UCB explainer simulation", () => {
  it("is deterministic for a seed", () => {
    expect(simulate(base).map((s) => s.chosen)).toEqual(simulate(base).map((s) => s.chosen));
  });

  it("tries each untried model first, then follows the UCB formula", () => {
    const steps = simulate(base);
    expect(steps[0].chosen).toBe("cheap");
    expect(steps[1].chosen).toBe("strong");
    for (const s of steps.slice(2)) {
      const { cheap, strong } = s.arms;
      const n = cheap.n + strong.n;
      for (const a of [cheap, strong]) {
        expect(a.bonus).toBeCloseTo(0.5 * Math.sqrt(Math.log(n) / a.n), 10);
        expect(a.score).toBeCloseTo(a.mean! + a.bonus!, 10);
      }
      expect(s.chosen).toBe(strong.score! > cheap.score! ? "strong" : "cheap");
    }
  });

  it("models the shift the experiments used: cheap is best on easy tasks, strong on hard ones", () => {
    expect(expectedReward("easy", "cheap")).toBeGreaterThan(expectedReward("easy", "strong"));
    expect(expectedReward("hard", "strong")).toBeGreaterThan(expectedReward("hard", "cheap"));
  });

  it("a sliding window counts only recent decisions", () => {
    const steps = simulate({ ...base, window: 20 });
    for (const s of steps.slice(25)) expect(s.arms.cheap.n + s.arms.strong.n).toBe(20);
  });

  it("both policies eventually move to the strong model after the shift", () => {
    for (const window of [null, 20]) {
      const steps = simulate({ ...base, steps: 300, shiftAt: 100, window });
      expect(adaptationSteps(steps, 100)).not.toBeNull();
    }
  });

  it("cumulative sums", () => {
    expect(cumulative([1, 2, 3])).toEqual([1, 3, 6]);
  });
});
