import { describe, expect, it } from "vitest";

import type { TraceEvent, WorkflowRun } from "@/types";

import {
  TraceLog,
  executionSummary,
  explainRun,
  missingEventCount,
  reduceNodeStates,
  timestampMicros,
} from "./runTrace";

let counter = 0;
const T0 = Date.parse("2026-12-02T10:00:00Z");

/** An event at `ms` after T0 (with optional extra microseconds). */
function ev(type: string, ms: number, extra: Partial<TraceEvent> = {}, metadata: Record<string, unknown> = {}): TraceEvent {
  counter += 1;
  return {
    event_id: `e${counter}`,
    run_id: "r", workflow_id: "w", workflow_version_id: "v",
    node_id: "", event_type: type, status: "running",
    timestamp: new Date(T0 + ms).toISOString(),
    latency_ms: 0, model_name: "", input_tokens: 0, output_tokens: 0, estimated_cost_usd: 0,
    tool_name: "", retry_count: 0, error_message: "",
    metadata_json: { seq: counter, fencing_token: 1, ...metadata },
    ...extra,
  };
}

const run = (over: Partial<WorkflowRun> = {}): WorkflowRun => ({
  id: "r", workflow_id: "w", workflow_version_id: "v", status: "completed", replay_of_run_id: null,
  input: {}, output: null, error_message: null, total_latency_ms: null, total_input_tokens: null,
  total_output_tokens: null, estimated_cost_usd: null, started_at: null, completed_at: null,
  created_at: "2026-12-02T10:00:00Z", updated_at: "2026-12-02T10:00:00Z", ...over,
});

const states = (events: TraceEvent[]) => reduceNodeStates({}, events);

describe("timestampMicros", () => {
  it("reads the store's and the stream's formats as the same instant", () => {
    const a = timestampMicros("2026-12-02T10:00:00.123456Z");
    expect(timestampMicros("2026-12-02T10:00:00.123456+00:00")).toBe(a);
    expect(timestampMicros("2026-12-02 10:00:00.123456")).toBe(a); // naive = UTC
    expect(timestampMicros("2026-12-02T12:00:00.123456+0200")).toBe(a);
  });

  it("keeps the microseconds that order same-millisecond events", () => {
    expect(timestampMicros("2026-12-02T10:00:00.123457Z") - timestampMicros("2026-12-02T10:00:00.123456Z")).toBe(1);
    expect(timestampMicros("2026-12-02T10:00:00.5Z") - timestampMicros("2026-12-02T10:00:00Z")).toBe(500_000);
  });
});

describe("TraceLog", () => {
  it("de-duplicates by event id and keeps emission order", () => {
    const log = new TraceLog();
    const a = ev("run_started", 0);
    const b = ev("node_started", 5);
    const c = ev("node_completed", 9);
    expect(log.add([a, b])).toHaveLength(2);
    const before = log.events;
    expect(log.add([b])).toHaveLength(0);
    expect(log.events).toBe(before); // unchanged: same array, no re-render
    log.add([c, a]);
    expect(log.events.map((e) => e.event_id)).toEqual([a.event_id, b.event_id, c.event_id]);
  });

  it("merges a history backfill that sorts before the live tail", () => {
    const log = new TraceLog();
    const early = ev("node_started", 1);
    const late = ev("node_completed", 50);
    log.add([late]);
    log.add([early]);
    expect(log.events.map((e) => e.event_id)).toEqual([early.event_id, late.event_id]);
  });

  it("breaks same-instant ties by seq", () => {
    const log = new TraceLog();
    const x = ev("node_started", 3, { node_id: "a" }, { seq: 2 });
    const y = ev("node_started", 3, { node_id: "b" }, { seq: 1 });
    log.add([x, y]);
    expect(log.events.map((e) => e.node_id)).toEqual(["b", "a"]);
  });
});

describe("missingEventCount", () => {
  it("is zero for a contiguous sequence and counts holes per worker attempt", () => {
    const mk = (seq: number, token: number) => ev("x", seq, {}, { seq, fencing_token: token });
    expect(missingEventCount([mk(1, 1), mk(2, 1), mk(3, 1)])).toBe(0);
    expect(missingEventCount([mk(1, 1), mk(3, 1), mk(1, 2), mk(4, 2)])).toBe(1 + 2);
  });
});

describe("reduceNodeStates", () => {
  it("tracks parallel nodes, retries, fallbacks, and only replaces touched nodes", () => {
    const s1 = states([
      ev("node_started", 0, { node_id: "a" }),
      ev("node_started", 1, { node_id: "b" }),
      ev("retry_scheduled", 2, { node_id: "a", error_message: "timeout" }),
      ev("fallback_used", 3, { node_id: "a", model_name: "big", error_message: "primary down" }, { fallback_model: "big" }),
      ev("model_completed", 4, { node_id: "a", model_name: "big", input_tokens: 10, output_tokens: 5, estimated_cost_usd: 0.01 }),
    ]);
    expect(s1.a.phase).toBe("running");
    expect(s1.b.phase).toBe("running");
    expect(s1.a).toMatchObject({ retries: 1, fallbackModel: "big", models: ["big"], inputTokens: 10 });
    const s2 = reduceNodeStates(s1, [ev("node_completed", 9, { node_id: "a", latency_ms: 9 })]);
    expect(s2.a.phase).toBe("completed");
    expect(s2.b).toBe(s1.b); // untouched node keeps its identity
    expect(s1.a.phase).toBe("running"); // previous state not mutated
  });

  it("records agent steps and the outcome of each tool call", () => {
    const s = states([
      ev("node_started", 0, { node_id: "ag" }),
      ev("agent_step", 1, { node_id: "ag" }, { iteration: 1, decision: "tool_calls", tools: ["calculator", "shell"] }),
      ev("tool_called", 2, { node_id: "ag", tool_name: "calculator" }, { call_index: 0, agent_call: true }),
      ev("tool_request_rejected", 3, { node_id: "ag", tool_name: "shell", error_message: "not in allowlist" }, { call_index: 1 }),
      ev("tool_completed", 4, { node_id: "ag", tool_name: "calculator", latency_ms: 3 }, { call_index: 0 }),
      ev("agent_step", 5, { node_id: "ag" }, { iteration: 2, decision: "final" }),
    ]).ag;
    expect(s.agentSteps.map((x) => x.decision)).toEqual(["tool_calls", "final"]);
    expect(s.toolCalls).toEqual([
      expect.objectContaining({ tool: "calculator", status: "completed", callIndex: 0, latencyMs: 3 }),
      expect.objectContaining({ tool: "shell", status: "rejected", error: "not in allowlist" }),
    ]);
  });

  it("marks skipped branches, reused checkpoints, recoveries, and reconciliation", () => {
    const s = states([
      ev("branch_selected", 0, { node_id: "router" }, { selected: ["yes"], evaluations: { yes: true, no: false }, default_used: false }),
      ev("node_skipped", 1, { node_id: "n_no" }, { reason: "not on a selected branch" }),
      ev("checkpoint_reused", 2, { node_id: "c" }),
      ev("node_started", 3, { node_id: "d" }),
      ev("node_started", 4, { node_id: "d" }), // restarted after recovery
      ev("tool_called", 5, { node_id: "t", tool_name: "send_email" }),
      ev("tool_reconciliation_required", 6, { node_id: "t", tool_name: "send_email", error_message: "outcome unknown" }),
      ev("node_failed", 7, { node_id: "t", error_message: "reconciliation required" }), // as the engine emits it
    ]);
    expect(s.router.branch).toEqual({ selected: ["yes"], evaluations: { yes: true, no: false }, defaultUsed: false });
    expect(s.n_no).toMatchObject({ phase: "skipped", skipReason: "not on a selected branch" });
    expect(s.c.phase).toBe("reused");
    expect(s.d.starts).toBe(2);
    expect(s.t.phase).toBe("needs_reconciliation");
    expect(s.t.toolCalls[0].status).toBe("needs_reconciliation");
  });
});

describe("executionSummary", () => {
  it("measures overlap, counts, and per-model usage", () => {
    const events = [
      ev("run_started", 0),
      ev("node_started", 0, { node_id: "a" }),
      ev("node_started", 1, { node_id: "b" }),
      ev("node_started", 2, { node_id: "c" }),
      ev("model_completed", 50, { node_id: "a", model_name: "m1", input_tokens: 3, output_tokens: 2, estimated_cost_usd: 0.5 }),
      ev("node_completed", 60, { node_id: "a", latency_ms: 60 }),
      ev("node_completed", 70, { node_id: "b", latency_ms: 69 }),
      ev("node_completed", 80, { node_id: "c", latency_ms: 78 }),
      ev("retry_scheduled", 81, { node_id: "c" }),
      ev("run_completed", 100),
    ];
    const r = run({ total_latency_ms: 100, created_at: "2026-12-02T09:59:59.000Z", started_at: "2026-12-02T10:00:00.000Z" });
    const s = executionSummary(r, events, states(events));
    expect(s.peakParallel).toBe(3);
    expect(s.parallelism).toBeCloseTo((60 + 69 + 78) / 100);
    expect(s.queueWaitMs).toBe(1000);
    expect(s.nodes.completed).toBe(3);
    expect(s.retries).toBe(1);
    expect(s.byModel).toEqual([{ model: "m1", calls: 1, tokens: 5, costUsd: 0.5 }]);
    expect(s.slowest[0]).toEqual({ nodeId: "c", ms: 78 });
  });
});

describe("explainRun", () => {
  const titles = (r: WorkflowRun, events: TraceEvent[]) => explainRun(r, events, states(events)).map((x) => x.title);

  it("names the failing node, its error, and what was tried first", () => {
    const events = [
      ev("node_started", 0, { node_id: "a" }),
      ev("retry_scheduled", 1, { node_id: "a" }),
      ev("fallback_used", 2, { node_id: "a" }, { fallback_model: "big" }),
      ev("node_failed", 3, { node_id: "a", error_message: "model unavailable" }),
      ev("run_failed", 4, { error_message: "node a failed" }),
    ];
    const [first] = explainRun(run({ status: "failed", termination_reason: "node_failed" }), events, states(events));
    expect(first).toMatchObject({ kind: "failed", nodeId: "a", title: "Failed at node a" });
    expect(first.detail).toContain("model unavailable");
    expect(first.detail).toContain("after 1 retry");
    expect(first.detail).toContain("fallback model big");
  });

  it("explains a budget stop with the numbers that caused it", () => {
    const events = [ev("budget_exceeded", 1, { node_id: "b" }, { kind: "cost", requested: 0.02, available: 0.01, limit: 0.05 })];
    const [first] = explainRun(run({ status: "failed", termination_reason: "budget_exceeded" }), events, states(events));
    expect(first.title).toBe("Stopped: the cost budget was exceeded at node b");
    expect(first.detail).toContain("$0.020000");
    expect(first.detail).toContain("$0.050000");
  });

  it("explains cancellation, reconciliation, and recovery", () => {
    expect(titles(run({ status: "cancelled" }), [ev("run_cancelled", 1)])[0]).toBe("Cancelled on request");
    const paused = titles(run({ status: "needs_reconciliation" }), [
      ev("tool_reconciliation_required", 1, { node_id: "t", tool_name: "send_email" }, { receipt_id: "rc1" }),
    ]);
    expect(paused).toEqual(["Paused: a tool call needs reconciliation", "send_email at node t"]);
    const recovered = explainRun(run(), [ev("run_recovered", 1, {}, { attempt: 2, completed_checkpoints: ["a", "b"] })], {});
    expect(recovered.find((x) => x.kind === "recovered")).toMatchObject({ title: "Recovered on attempt 2" });
    expect(recovered.find((x) => x.kind === "recovered")?.detail).toContain("reused 2 completed checkpoints (a, b)");
  });

  it("explains model selection and skipped branches", () => {
    const events = [
      ev("routing_decision", 1, { node_id: "ag" }, { policy: "ucb", selected_model: "small", reason: "ucb: highest score (exploit)" }),
      ev("branch_selected", 2, { node_id: "rt" }, { selected: ["urgent"], evaluations: { urgent: true }, default_used: false }),
      ev("node_skipped", 3, { node_id: "slow_path" }, { reason: "not on a selected branch" }),
    ];
    const t = titles(run(), events);
    expect(t).toContain("ag: small chosen by the ucb policy");
    expect(t).toContain("rt: took urgent");
    const branchDetail = explainRun(run(), [
      ev("branch_selected", 4, { node_id: "r2" }, { selected: ["b"], evaluations: { a: false, b: true, c: false }, default_used: false }),
    ], states([ev("branch_selected", 4, { node_id: "r2" }, { selected: ["b"], evaluations: { a: false, b: true, c: false }, default_used: false })]));
    expect(branchDetail.find((x) => x.kind === "branch")?.detail).toBe("Conditions: b matched; a did not match; c did not match.");
    expect(t).toContain("Skipped 1 node: slow_path");
  });
});

describe("media activity (from a media step's own events)", () => {
  const at = (type: string, ms: number, node: string, metadata: Record<string, unknown>) => ev(type, ms, { node_id: node }, metadata);

  it("lists loaded files once, with PDFs named as such, and keeps the result line", () => {
    const states = reduceNodeStates({}, [
      at("node_started", 0, "doc", {}),
      at("artifact_loaded", 5, "doc", { artifact_id: "a1", filename: "inv.pdf", kind: "document" }),
      at("document_processed", 600, "doc", { pages_read: 1, page_count: 1, methods: { ocr: 1 } }),
      at("capability_filtered", 610, "doc", { selected_model: "qwen2.5:3b" }),
      // a restart after a crash loads the same file again
      at("node_started", 900, "doc", {}),
      at("artifact_loaded", 905, "doc", { artifact_id: "a1", filename: "inv.pdf", kind: "document" }),
    ]);
    expect(states.doc.media).toEqual({
      files: [{ id: "a1", name: "inv.pdf", kind: "pdf" }], note: "1/1 pages · ocr", processor: "qwen2.5:3b",
    });
  });

  it("summarises speech and retrieval results", () => {
    const states = reduceNodeStates({}, [
      at("artifact_loaded", 0, "hear", { artifact_id: "c1", filename: "call.wav", kind: "audio" }),
      at("transcription_completed", 700, "hear", { audio_seconds: 9.932, segment_count: 2, language: "en", cache_hit: false }),
      at("retrieval_completed", 800, "find", { result_count: 3, top_score: 0.8371 }),
    ]);
    expect(states.hear.media?.note).toBe("9.9 s · 2 segments · en");
    expect(states.find.media?.note).toBe("3 passages · top 0.84");
  });

  it("records a move to the user's own key, and leaves agents' capability events alone", () => {
    const states = reduceNodeStates({}, [
      at("capability_filtered", 0, "agent", { selected_model: "qwen2.5:3b" }),
      at("artifact_loaded", 5, "see", { artifact_id: "i1", filename: "alert.png", kind: "image" }),
      at("resource_switched", 10, "see", { from_resource: "free", selected_resource: "byok" }),
    ]);
    expect(states.agent.media).toBeUndefined();
    expect(states.see.media?.switchedTo).toBe("byok");
  });

  it("does not share the files array between successive states", () => {
    const s1 = reduceNodeStates({}, [at("artifact_loaded", 0, "doc", { artifact_id: "a1", filename: "a.pdf", kind: "document" })]);
    const s2 = reduceNodeStates(s1, [at("artifact_loaded", 1, "doc", { artifact_id: "a2", filename: "b.pdf", kind: "document" })]);
    expect(s1.doc.media?.files).toHaveLength(1);
    expect(s2.doc.media?.files).toHaveLength(2);
  });
});
