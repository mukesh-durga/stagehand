import { describe, expect, it } from "vitest";

import { untilReset } from "./QuotaPanel";

describe("untilReset", () => {
  const now = Date.parse("2026-12-03T15:28:10Z");

  it("gives hours and minutes until the daily reset", () => {
    expect(untilReset("2026-12-04T00:00:00+00:00", now)).toBe("8 h 31 min");
    expect(untilReset("2026-12-03T15:40:10Z", now)).toBe("12 min");
  });

  it("never shows a negative or zero-minute countdown", () => {
    expect(untilReset("2026-12-03T15:28:40Z", now)).toBe("under a minute");
    expect(untilReset("2026-12-03T15:00:00Z", now)).toBe("now");
    expect(untilReset("not a date", now)).toBe("now");
  });
});
