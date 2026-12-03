import { describe, expect, it } from "vitest";

// @ts-expect-error - plain ESM module shared with vite.config.ts, no type declarations
import { buildCsp } from "../../csp.mjs";

const directive = (csp: string, name: string) =>
  csp.split("; ").find((d) => d.startsWith(`${name} `)) ?? "";

describe("buildCsp", () => {
  it("allows the API origin over http(s) and ws(s) when the base is absolute", () => {
    const c = directive(buildCsp({ apiBaseUrl: "https://api.example.org" }), "connect-src");
    expect(c).toBe("connect-src 'self' https://api.example.org wss://api.example.org");
  });

  it("accepts a relative same-origin base (Vercel /api rewrite) instead of throwing", () => {
    const csp = buildCsp({ apiBaseUrl: "/api", wsBaseUrl: "wss://api.example.org" });
    expect(directive(csp, "connect-src")).toBe("connect-src 'self' https://api.example.org wss://api.example.org");
  });

  it("adds a separate upload origin and keeps the list free of duplicates", () => {
    const csp = buildCsp({ apiBaseUrl: "/api", wsBaseUrl: "wss://api.example.org", uploadBaseUrl: "https://api.example.org" });
    expect(directive(csp, "connect-src")).toBe("connect-src 'self' https://api.example.org wss://api.example.org");
  });

  it("lets audio previews play from blob: URLs and still forbids inline script and framing", () => {
    const csp = buildCsp({ apiBaseUrl: "http://localhost:8000" });
    expect(directive(csp, "media-src")).toBe("media-src 'self' blob:");
    expect(directive(csp, "script-src")).toBe("script-src 'self'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(buildCsp({ forMeta: true })).not.toContain("frame-ancestors");
  });
});
