import { describe, expect, it } from "vitest";

import type { Artifact } from "@/types";

import { retention, selectFiles } from "./FilesPage";

const NOW = Date.parse("2026-12-03T12:00:00Z");
const file = (filename: string, size_bytes = 1): Artifact => ({
  id: filename, kind: "text", media_type: "text/plain", filename, size_bytes, sha256: "0".repeat(64), status: "ready",
  metadata: {}, source: "upload", parent_id: null, created_at: null, expires_at: null,
});

describe("retention", () => {
  it("says a file without an expiry is kept until deleted", () => {
    expect(retention({ expires_at: null }, NOW)).toEqual({ state: "none", text: "kept until you delete it" });
  });

  it("gives the date while there is more than a week left", () => {
    expect(retention({ expires_at: "2027-01-02T00:00:00Z" }, NOW).state).toBe("kept");
  });

  it("warns in the last week and counts days", () => {
    expect(retention({ expires_at: "2026-12-06T12:00:00Z" }, NOW)).toEqual({ state: "soon", text: "deleted in 3 days" });
    expect(retention({ expires_at: "2026-12-03T18:00:00Z" }, NOW)).toEqual({ state: "soon", text: "deleted within a day" });
  });

  it("marks a file past its date as expired (runs can no longer read it)", () => {
    expect(retention({ expires_at: "2026-12-03T11:59:00Z" }, NOW).state).toBe("expired");
  });
});

describe("selectFiles", () => {
  const items = [file("Invoice-March.pdf", 30), file("call_urgent.wav", 900), file("invoice-april.pdf", 10)];

  it("matches every word of the query against the name, ignoring case", () => {
    expect(selectFiles(items, "invoice", "newest").map((a) => a.filename)).toEqual(["Invoice-March.pdf", "invoice-april.pdf"]);
    expect(selectFiles(items, "INVOICE april", "newest").map((a) => a.filename)).toEqual(["invoice-april.pdf"]);
    expect(selectFiles(items, "  ", "newest")).toHaveLength(3);
    expect(selectFiles(items, "nothing", "newest")).toEqual([]);
  });

  it("keeps the API order for newest, and sorts by name or size without touching the input", () => {
    expect(selectFiles(items, "", "newest").map((a) => a.filename)).toEqual(items.map((a) => a.filename));
    expect(selectFiles(items, "", "name").map((a) => a.filename)).toEqual(["call_urgent.wav", "invoice-april.pdf", "Invoice-March.pdf"]);
    expect(selectFiles(items, "", "largest").map((a) => a.size_bytes)).toEqual([900, 30, 10]);
    expect(items[0].filename).toBe("Invoice-March.pdf");
  });
});
