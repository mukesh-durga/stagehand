import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/** Minimal in-memory localStorage. */
class MemoryStorage {
  data = new Map<string, string>();
  getItem(k: string) {
    return this.data.has(k) ? (this.data.get(k) as string) : null;
  }
  setItem(k: string, v: string) {
    this.data.set(k, v);
  }
  removeItem(k: string) {
    this.data.delete(k);
  }
}

const tokenResponse = (access: string) => ({
  access_token: access,
  token_type: "bearer",
  expires_in: 900,
  csrf_token: "csrf-1",
  user: { id: "u1", name: "Ada", email: "ada@example.com", role: "user" as const, created_at: "" },
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

async function load() {
  vi.resetModules();
  return import("./auth");
}

describe("session client", () => {
  let storage: MemoryStorage;
  let fetchMock: ReturnType<typeof vi.fn>;
  let signedOut: number;

  beforeEach(() => {
    storage = new MemoryStorage();
    vi.stubGlobal("localStorage", storage);
    const target = new EventTarget();
    signedOut = 0;
    target.addEventListener("stagehand:signed-out", () => {
      signedOut += 1;
    });
    vi.stubGlobal("window", target);
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps the access token out of storage and removes the legacy stored token", async () => {
    storage.setItem("stagehand_access_token", "old-24h-token");
    const auth = await load();
    expect(storage.getItem("stagehand_access_token")).toBeNull();
    auth.setSession(tokenResponse("acc-1"));
    expect(auth.getToken()).toBe("acc-1");
    expect([...storage.data.values()].join(" ")).not.toContain("acc-1");
    expect(storage.getItem("stagehand_csrf")).toBe("csrf-1");
  });

  it("restores a session after reload with one refresh shared by concurrent callers", async () => {
    storage.setItem("stagehand_user", JSON.stringify(tokenResponse("x").user));
    storage.setItem("stagehand_csrf", "csrf-1");
    fetchMock.mockResolvedValue(json(200, tokenResponse("acc-2")));
    const auth = await load();
    expect(auth.getToken()).toBeNull();
    expect(auth.hasSession()).toBe(true);
    const [a, b, c] = await Promise.all([
      auth.refreshAccessToken(),
      auth.ensureAccessToken(),
      auth.refreshAccessToken(),
    ]);
    expect([a, b, c]).toEqual(["acc-2", "acc-2", "acc-2"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/auth\/refresh$/);
    expect(init.credentials).toBe("include");
    expect(init.headers["X-CSRF-Token"]).toBe("csrf-1");
  });

  it("retries a 409 (another tab is rotating the cookie) and then succeeds", async () => {
    vi.useFakeTimers();
    storage.setItem("stagehand_user", "{}");
    storage.setItem("stagehand_csrf", "csrf-1");
    fetchMock
      .mockResolvedValueOnce(json(409, { detail: { error: "refresh_in_progress" } }))
      .mockResolvedValueOnce(json(200, tokenResponse("acc-3")));
    const auth = await load();
    const pending = auth.refreshAccessToken();
    await vi.advanceTimersByTimeAsync(300);
    expect(await pending).toBe("acc-3");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it("ends the local session when the server refuses the refresh", async () => {
    storage.setItem("stagehand_user", "{}");
    storage.setItem("stagehand_csrf", "csrf-1");
    fetchMock.mockResolvedValue(json(401, { detail: "Refresh token reuse detected; session revoked" }));
    const auth = await load();
    expect(await auth.refreshAccessToken()).toBeNull();
    expect(auth.hasSession()).toBe(false);
    expect(storage.getItem("stagehand_csrf")).toBeNull();
    expect(signedOut).toBe(1);
  });

  it("keeps the session hint when offline", async () => {
    storage.setItem("stagehand_user", "{}");
    storage.setItem("stagehand_csrf", "csrf-1");
    fetchMock.mockRejectedValue(new TypeError("network"));
    const auth = await load();
    expect(await auth.refreshAccessToken()).toBeNull();
    expect(auth.hasSession()).toBe(true);
  });

  it("logs out on the server with the access token and CSRF token, then locally", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    const auth = await load();
    auth.setSession(tokenResponse("acc-4"));
    await auth.logout();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/auth\/logout$/);
    expect(init.headers.Authorization).toBe("Bearer acc-4");
    expect(init.headers["X-CSRF-Token"]).toBe("csrf-1");
    expect(auth.getToken()).toBeNull();
    expect(auth.hasSession()).toBe(false);
  });
});
