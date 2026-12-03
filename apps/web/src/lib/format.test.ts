import { describe, expect, it } from "vitest";

import { costKindOf, formatCost } from "./format";

describe("cost display", () => {
  it("never shows local inference as spending", () => {
    expect(formatCost(0, costKindOf(["local_compute", "local_compute"]))).toBe("free · local");
  });
  it("labels mock-provider costs as simulated", () => {
    expect(formatCost(0.0012, costKindOf(["simulated"]))).toBe("$0.0012 simulated");
  });
  it("shows priced and mixed costs as amounts", () => {
    expect(formatCost(0.034, costKindOf(["price_table"]))).toBe("$0.03");
    expect(costKindOf(["local_compute", "price_table"])).toBe("mixed");
    expect(formatCost(0.00001, "priced")).toBe("<$0.0001");
  });
  it("shows unknown cost as a dash and ignores missing sources", () => {
    expect(formatCost(null)).toBe("—");
    expect(costKindOf([undefined, ""])).toBe("none");
  });
});
