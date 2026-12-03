import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class MemoryStorage {
  data = new Map<string, string>();
  getItem(k: string) {
    return this.data.get(k) ?? null;
  }
  setItem(k: string, v: string) {
    this.data.set(k, v);
  }
  removeItem(k: string) {
    this.data.delete(k);
  }
}

describe("listArtifacts paging (Phase 64)", () => {
  let urls: string[];

  beforeEach(() => {
    urls = [];
    vi.stubGlobal("localStorage", new MemoryStorage());
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      urls.push(String(input));
      return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
    }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends kind, limit and offset so the Files page can go past the first page", async () => {
    vi.resetModules();
    const { listArtifacts } = await import("./api");
    await listArtifacts();
    await listArtifacts("audio", { limit: 100 });
    await listArtifacts("image", { limit: 100, offset: 200 });
    const qs = urls.map((u) => new URL(u, "http://x").search);
    expect(qs).toEqual(["", "?kind=audio&limit=100", "?kind=image&limit=100&offset=200"]);
  });
});
