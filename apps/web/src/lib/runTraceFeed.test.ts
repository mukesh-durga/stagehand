import { describe, expect, it, vi } from "vitest";

import type { TraceEvent } from "@/types";

import { missingEventCount } from "./runTrace";
import { BACKFILL_DELAY_MS, HISTORY_PAGE, RunTraceFeed, type FeedDeps } from "./runTraceFeed";
import type { StreamState, TraceSocketHandlers } from "./ws";

vi.mock("./auth", () => ({ getToken: () => null, hasSession: () => false, refreshAccessToken: async () => null }));

const T0 = Date.parse("2026-12-02T10:00:00Z");
const ev = (seq: number, type = "node_started", node_id = `n${seq}`): TraceEvent => ({
  event_id: `e${seq}`, run_id: "r", workflow_id: "w", workflow_version_id: "v", node_id, event_type: type,
  status: "", timestamp: new Date(T0 + seq).toISOString(), latency_ms: 0, model_name: "", input_tokens: 0,
  output_tokens: 0, estimated_cost_usd: 0, tool_name: "", retry_count: 0, error_message: "",
  metadata_json: { seq, fencing_token: 1 },
});

/** Deterministic deps: manual frame queue, manual timers, scripted history and socket. */
function harness(stored: TraceEvent[] = [], { history = true } = {}) {
  const frames: (() => void)[] = [];
  const timers: { fn: () => void; ms: number }[] = [];
  const requests: number[] = [];
  let handlers: TraceSocketHandlers | null = null;
  const conn = { close: vi.fn(), resume: vi.fn() };
  const stopped: StreamState[] = [];
  const deps: FeedDeps = {
    fetchPage: async (_run, offset, limit) => {
      requests.push(offset);
      return { events: stored.slice(offset, offset + limit), total: stored.length };
    },
    connect: (_run, h) => {
      handlers = h;
      return conn;
    },
    schedule: (fn) => void frames.push(fn),
    setTimer: (fn, ms) => timers.push({ fn, ms }),
    clearTimer: () => {},
  };
  const onChange = vi.fn();
  const feed = new RunTraceFeed("r", { history, onChange, onStreamStopped: (s) => stopped.push(s) }, deps);
  return {
    feed, conn, onChange, requests, timers, stopped,
    socket: () => handlers!,
    frame: () => frames.splice(0).forEach((f) => f()),
    frames,
  };
}

describe("RunTraceFeed", () => {
  it("applies a burst of live events in one frame", () => {
    const h = harness();
    h.feed.goLive();
    for (let i = 1; i <= 1000; i++) h.socket().onEvent(ev(i));
    expect(h.frames).toHaveLength(1); // one scheduled flush, not 1000
    h.frame();
    expect(h.feed.flushes).toBe(1);
    expect(h.feed.events).toHaveLength(1000);
    expect(Object.keys(h.feed.states)).toHaveLength(1000);
  });

  it("loads every page of the stored trace in order", async () => {
    const stored = Array.from({ length: HISTORY_PAGE * 2 + 5 }, (_, i) => ev(i + 1));
    const h = harness(stored);
    await h.feed.loadHistory();
    h.frame();
    expect(h.requests).toEqual([0, HISTORY_PAGE, HISTORY_PAGE * 2]);
    expect(h.feed.historyTotal).toBe(stored.length);
    expect(h.feed.events.map((e) => e.event_id)).toEqual(stored.map((e) => e.event_id));
    expect(h.feed.historyLoading).toBe(false);
  });

  it("fills events the live stream dropped from the store once the stream ends", async () => {
    const stored = [ev(1, "run_started", ""), ev(2), ev(3), ev(4, "run_completed", "")];
    const h = harness([]);
    await h.feed.loadHistory(); // nothing stored yet
    h.feed.goLive();
    [stored[0], stored[1], stored[3]].forEach((e) => h.socket().onEvent(e)); // #3 was dropped
    h.frame();
    expect(missingEventCount(h.feed.events)).toBe(1);
    h.socket().onState?.("ended");
    expect(h.stopped).toEqual(["ended"]);
    expect(h.timers.map((t) => t.ms)).toEqual([BACKFILL_DELAY_MS]); // the store is written in batches
    // The store now has everything.
    (h.feed as unknown as { deps: FeedDeps }).deps.fetchPage = async () => ({ events: stored, total: 4 });
    h.timers[0].fn();
    await vi.waitFor(() => expect(h.feed.historyLoading).toBe(false));
    h.frame();
    expect(h.feed.events.map((e) => e.event_id)).toEqual(["e1", "e2", "e3", "e4"]);
    expect(missingEventCount(h.feed.events)).toBe(0);
  });

  it("refolds node state when a backfill sorts before what was already shown", () => {
    const h = harness();
    h.feed.goLive();
    h.socket().onEvent(ev(5, "node_completed", "a")); // live: only the completion arrived
    h.frame();
    h.feed.enqueue([ev(2, "node_started", "a")]); // backfill: the earlier start
    h.frame();
    expect(h.feed.states.a.phase).toBe("completed"); // not "running"
    expect(h.feed.states.a.starts).toBe(1);
  });

  it("backfills after a reset, resumes a paused stream, and does not reconnect from scratch", () => {
    const h = harness();
    h.feed.goLive();
    h.socket().onReset?.();
    expect(h.timers).toHaveLength(1);
    h.socket().onState?.("paused");
    expect(h.stopped).toEqual(["paused"]);
    h.feed.goLive(); // the run was resumed after reconciliation
    expect(h.conn.resume).toHaveBeenCalledTimes(1);
  });

  it("does not backfill when it only streams (builder)", () => {
    const h = harness([], { history: false });
    h.feed.goLive();
    h.socket().onState?.("ended");
    expect(h.timers).toHaveLength(0);
  });

  it("ignores a slower, superseded history load and stops after dispose", async () => {
    let release!: () => void;
    const h = harness();
    const deps = (h.feed as unknown as { deps: FeedDeps }).deps;
    deps.fetchPage = () =>
      new Promise((resolve) => (release = () => resolve({ events: [ev(1)], total: 1 })));
    const first = h.feed.loadHistory();
    const releaseFirst = release;
    deps.fetchPage = async () => ({ events: [ev(2)], total: 1 });
    await h.feed.loadHistory();
    releaseFirst();
    await first;
    h.frame();
    expect(h.feed.events.map((e) => e.event_id)).toEqual(["e2"]);
    h.feed.goLive();
    h.feed.dispose();
    expect(h.conn.close).toHaveBeenCalled();
    h.socket().onEvent(ev(9));
    expect(h.frames).toHaveLength(0);
  });
});
