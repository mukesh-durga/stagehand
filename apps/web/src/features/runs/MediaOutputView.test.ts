import { describe, expect, it } from "vitest";

import { locateValue } from "./MediaOutputView";

describe("locateValue (highlighting a field's value in its page evidence)", () => {
  const snippet = "Northwind Trading Invoice INV-7731 Date: 2026-02-09 Amount payable: 2,480.00";
  const cut = (v: unknown) => { const at = locateValue(snippet, v); return at ? snippet.slice(at[0], at[1]) : null; };

  it("finds text values, ignoring case", () => {
    expect(cut("INV-7731")).toBe("INV-7731");
    expect(cut("inv-7731")).toBe("INV-7731");
    expect(cut("2026-02-09")).toBe("2026-02-09");
  });

  it("finds a number in its printed form, with separators and trailing zeros", () => {
    expect(cut(2480)).toBe("2,480.00");
    expect(locateValue("TOTAL DUE 96.40", 96.4)).toEqual([10, 15]);
    expect(locateValue("Total 1,234,567", 1234567)).toEqual([6, 15]);
  });

  it("marks nothing when the value is absent or empty", () => {
    expect(cut("PO-0448")).toBeNull();
    expect(cut(null)).toBeNull();
    expect(cut("")).toBeNull();
    expect(cut(99999)).toBeNull();
  });
});
