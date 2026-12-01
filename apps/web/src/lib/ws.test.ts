import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { connectRunTrace } from "./ws";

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
    expect(second.url).toMatch(/\?after=2$/);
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

  it("gives up after bounded exponential backoff", () => {
    connectRunTrace("r", { onEvent: () => {} });
    for (let i = 0; i < 10; i++) {
      FakeSocket.instances[FakeSocket.instances.length - 1].drop();
      vi.advanceTimersByTime(6_000);
    }
    expect(FakeSocket.instances).toHaveLength(7); // initial + 6 reconnects
  });
});
