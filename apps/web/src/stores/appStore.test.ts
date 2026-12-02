import { beforeEach, describe, expect, it } from "vitest";

import { useAppStore } from "./appStore";

const reset = () =>
  useAppStore.setState({ backendStatus: "unknown", dbStatus: "unknown", healthError: null, healthCheckedAt: null });

describe("refreshHealth (A-FE-5)", () => {
  beforeEach(reset);

  it("sets both indicators from the probes", async () => {
    await useAppStore.getState().refreshHealth({
      api: async () => ({ status: "ok" }),
      db: async () => ({ database: "connected" }),
    });
    const s = useAppStore.getState();
    expect([s.backendStatus, s.dbStatus, s.healthError]).toEqual(["online", "online", null]);
    expect(s.healthCheckedAt).not.toBeNull();
  });

  it("marks both offline when the API is unreachable", async () => {
    await useAppStore.getState().refreshHealth({
      api: async () => { throw new Error("down"); },
      db: async () => ({ database: "connected" }),
    });
    const s = useAppStore.getState();
    expect([s.backendStatus, s.dbStatus]).toEqual(["offline", "offline"]);
    expect(s.healthError).toMatch(/backend API/);
  });

  it("distinguishes a database outage from an API outage", async () => {
    await useAppStore.getState().refreshHealth({
      api: async () => ({ status: "ok" }),
      db: async () => { throw new Error("db down"); },
    });
    const s = useAppStore.getState();
    expect([s.backendStatus, s.dbStatus]).toEqual(["online", "offline"]);
    expect(s.healthError).toMatch(/database/);
  });

  it("shares one in-flight check between concurrent callers", async () => {
    let calls = 0;
    const probes = { api: async () => { calls += 1; return { status: "ok" }; }, db: async () => ({ database: "connected" }) };
    await Promise.all([1, 2, 3].map(() => useAppStore.getState().refreshHealth(probes)));
    expect(calls).toBe(1);
  });
});
