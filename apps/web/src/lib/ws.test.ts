import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as auth from "./auth";
import { connectRunTrace } from "./ws";

vi.mock("./auth", () => ({
  getToken: vi.fn(() => "tok-1"),
  hasSession: vi.fn(() => true),
  refreshAccessToken: vi.fn(async () => null), // default: the session cannot be refreshed
}));

/** Minimal WebSocket double driven by the test. */
class FakeSocket {
  static instances: FakeSocket[] = [];
  onopen: (() => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  constructor(
    public url: string,
    public protocols?: string[],
  ) {
    FakeSocket.instances.push(this);
  }
  close() {
    this.onclose?.({ code: 1000 });
  }
  emit(obj: unknown) {
    this.onmessage?.({ data: JSON.stringify(obj) });
  }
  drop(code = 1006) {
    this.onclose?.({ code });
  }
}

const ev = (type: string) => ({ event_type: type, event_id: Math.random().toString() });

describe("connectRunTrace", () => {
  beforeEach(() => {
    FakeSocket.instances = [];
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", FakeSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("resumes from the received offset after an unexpected drop", () => {
    const seen: string[] = [];
    connectRunTrace("run-1", { onEvent: (e) => seen.push(e.event_type) });
    const first = FakeSocket.instances[0];
    expect(first.url).toMatch(/\/ws\/runs\/run-1$/);
    first.emit({ type: "connected" }); // system message: not counted
    first.emit(ev("run_started"));
    first.emit(ev("node_started"));
    first.drop();
    vi.advanceTimersByTime(600);
    const second = FakeSocket.instances[1];
    expect(second.url).toMatch(/\?after=2&last_event_id=[^&]+$/);
    second.emit(ev("run_completed"));
    expect(seen).toEqual(["run_started", "node_started", "run_completed"]);
  });

  it("does not reconnect after a terminal event, a manual close, or an auth rejection", () => {
    const a = connectRunTrace("r", { onEvent: () => {} });
    FakeSocket.instances[0].emit(ev("run_failed"));
    FakeSocket.instances[0].drop();
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.instances).toHaveLength(1);

    connectRunTrace("r", { onEvent: () => {} });
    FakeSocket.instances[1].drop(4401);
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.instances).toHaveLength(2);

    const c = connectRunTrace("r", { onEvent: () => {} });
    c.close();
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.instances).toHaveLength(3);
    a.close();
  });

  it("sends the in-memory token as a subprotocol, never in the URL", () => {
    connectRunTrace("r", { onEvent: () => {} });
    expect(FakeSocket.instances[0].protocols).toEqual(["bearer", "tok-1"]);
    expect(FakeSocket.instances[0].url).not.toContain("tok-1");
  });

  it("refreshes once after an auth rejection and resumes from the received offset", async () => {
    vi.mocked(auth.refreshAccessToken).mockResolvedValueOnce("tok-2");
    let closed = 0;
    connectRunTrace("r", { onEvent: () => {}, onClose: () => (closed += 1) });
    FakeSocket.instances[0].emit(ev("run_started"));
    FakeSocket.instances[0].drop(4401); // access token expired
    await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(2));
    expect(FakeSocket.instances[1].protocols).toEqual(["bearer", "tok-2"]);
    expect(FakeSocket.instances[1].url).toContain("?after=1");
    FakeSocket.instances[1].drop(4401); // still rejected (session ended): stop
    await vi.waitFor(() => expect(closed).toBe(1));
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.instances).toHaveLength(2);
  });

  it("restores the token after a reload before connecting", async () => {
    vi.mocked(auth.getToken).mockReturnValueOnce(null);
    vi.mocked(auth.refreshAccessToken).mockResolvedValueOnce("tok-3");
    connectRunTrace("r", { onEvent: () => {} });
    expect(FakeSocket.instances).toHaveLength(0);
    await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(1));
    expect(FakeSocket.instances[0].protocols).toEqual(["bearer", "tok-3"]);
  });

  it("gives up after bounded exponential backoff", () => {
    connectRunTrace("r", { onEvent: () => {} });
    for (let i = 0; i < 10; i++) {
      FakeSocket.instances[FakeSocket.instances.length - 1].drop();
      vi.advanceTimersByTime(6_000);
    }
    expect(FakeSocket.instances).toHaveLength(7); // initial + 6 reconnects
  });

  // --- Phase 22: delivery contract ---

  const at = (type: string, offset: number, id = `${type}-${offset}`) => ({
    event_type: type, event_id: id, stream_offset: offset,
  });

  it("delivers each event once even when the server repeats it", () => {
    const seen: string[] = [];
    connectRunTrace("r", { onEvent: (e) => seen.push(e.event_id) });
    const s0 = FakeSocket.instances[0];
    s0.emit(at("run_started", 0));
    s0.emit(at("node_started", 1));
    s0.drop();
    vi.advanceTimersByTime(600);
    const s1 = FakeSocket.instances[1];
    s1.emit(at("node_started", 1)); // at-least-once: repeated after a reconnect
    s1.emit(at("node_completed", 2));
    expect(seen).toEqual(["run_started-0", "node_started-1", "node_completed-2"]);
  });

  it("resumes from the server's offsets, not a count of delivered events", () => {
    connectRunTrace("r", { onEvent: () => {} });
    const s0 = FakeSocket.instances[0];
    s0.emit(at("run_started", 0));
    s0.emit(at("node_started", 3)); // offsets 1-2 were unreadable and skipped by the server
    s0.drop();
    vi.advanceTimersByTime(600);
    expect(FakeSocket.instances[1].url).toMatch(/\?after=4&last_event_id=node_started-3$/);
  });

  it("treats reconciliation as a pause that resume() continues from", () => {
    const states: string[] = [];
    const seen: string[] = [];
    const conn = connectRunTrace("r", {
      onEvent: (e) => seen.push(e.event_type),
      onState: (s) => states.push(s),
    });
    const s0 = FakeSocket.instances[0];
    s0.onopen?.();
    s0.emit(at("run_needs_reconciliation", 5));
    expect(states[states.length - 1]).toBe("live"); // the event alone is not terminal
    s0.emit({ type: "paused", status: "needs_reconciliation" });
    s0.close();
    vi.advanceTimersByTime(10_000);
    expect(FakeSocket.instances).toHaveLength(1); // no automatic reconnect while paused
    expect(states[states.length - 1]).toBe("paused");
    conn.resume(); // the user resolved the receipt and resumed the run
    const s1 = FakeSocket.instances[1];
    expect(s1.url).toMatch(/\?after=6&last_event_id=run_needs_reconciliation-5$/);
    s1.emit(at("run_completed", 9));
    expect(seen).toEqual(["run_needs_reconciliation", "run_completed"]);
    expect(states[states.length - 1]).toBe("ended");
  });

  it("restarts from 0 and asks for a backfill when the live list was recreated", () => {
    let resets = 0;
    const seen: string[] = [];
    connectRunTrace("r", { onEvent: (e) => seen.push(e.event_id), onReset: () => (resets += 1) });
    const s0 = FakeSocket.instances[0];
    s0.emit(at("run_started", 0));
    s0.emit(at("node_started", 1));
    s0.emit({ type: "stream_reset", after: 0 });
    s0.emit(at("node_started", 0, "node_started-1")); // the same event in the new list: dropped
    s0.emit(at("node_completed", 1));
    expect(resets).toBe(1);
    expect(seen).toEqual(["run_started-0", "node_started-1", "node_completed-1"]);
    s0.drop();
    vi.advanceTimersByTime(600);
    expect(FakeSocket.instances[1].url).toMatch(/\?after=2&/);
  });

  it("reports a give-up as disconnected, and resume() tries again", () => {
    const states: string[] = [];
    const conn = connectRunTrace("r", { onEvent: () => {}, onState: (s) => states.push(s) });
    for (let i = 0; i < 7; i++) {
      FakeSocket.instances[FakeSocket.instances.length - 1].drop();
      vi.advanceTimersByTime(6_000);
    }
    expect(states[states.length - 1]).toBe("disconnected");
    conn.resume();
    expect(FakeSocket.instances).toHaveLength(8);
    FakeSocket.instances[7].onopen?.();
    expect(states[states.length - 1]).toBe("live");
  });
});

describe("wsBase (Phase 61: same-origin proxy deployments)", () => {
  it("keeps absolute ws(s) URLs and resolves relative ones on the page host", async () => {
    const { wsBase } = await import("@/lib/ws");
    expect(wsBase("wss://api.example.org", { protocol: "https:", host: "app.example.org" })).toBe(
      "wss://api.example.org",
    );
    expect(wsBase("/api", { protocol: "https:", host: "app.example.org" })).toBe("wss://app.example.org/api");
    expect(wsBase("/api", { protocol: "http:", host: "localhost:5173" })).toBe("ws://localhost:5173/api");
  });
});
