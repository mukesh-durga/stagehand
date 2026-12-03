import { describe, expect, it } from "vitest";

import type { TraceEvent } from "@/types";

import { buildCallSpans } from "./spans";

let n = 0;
const ev = (type: string, node_id: string, at: number, extra: Partial<TraceEvent> = {}): TraceEvent => ({
  event_id: `e${++n}`, run_id: "r", workflow_id: "w", workflow_version_id: "v", node_id, event_type: type,
  status: "", timestamp: new Date(1_700_000_000_000 + at).toISOString(), latency_ms: 0, model_name: "",
  input_tokens: 0, output_tokens: 0, estimated_cost_usd: 0, tool_name: "", retry_count: 0, error_message: "",
  metadata_json: {}, ...extra,
});

describe("buildCallSpans", () => {
  it("pairs model and tool calls into spans with durations", () => {
    const spans = buildCallSpans([
      ev("node_started", "solve", 0, { metadata_json: { node_type: "agent" } }),
      ev("model_called", "solve", 10, { model_name: "qwen2.5:3b" }),
      ev("model_completed", "solve", 410, { model_name: "qwen2.5:3b", input_tokens: 30, output_tokens: 12 }),
      ev("tool_called", "solve", 420, { tool_name: "calculator" }),
      ev("tool_completed", "solve", 425, { tool_name: "calculator" }),
      ev("model_called", "solve", 430, { model_name: "qwen2.5:3b" }),
      ev("model_completed", "solve", 800, { model_name: "qwen2.5:3b" }),
    ]);
    const list = spans.byNode.get("solve")!;
    expect(list.map((s) => [s.kind, s.name, s.status, (s.endUs! - s.startUs) / 1000])).toEqual([
      ["model", "qwen2.5:3b", "completed", 400],
      ["tool", "calculator", "completed", 5],
      ["model", "qwen2.5:3b", "completed", 370],
    ]);
    expect(list[0].tokens).toBe(42);
    expect(spans.nodeType.get("solve")).toBe("agent");
    expect(spans.total).toBe(3);
  });

  it("closes a model call as failed when a retry or fallback follows, and leaves an in-flight call open", () => {
    const spans = buildCallSpans([
      ev("model_called", "a", 0, { model_name: "missing" }),
      ev("retry_scheduled", "a", 50),
      ev("model_called", "a", 60, { model_name: "missing" }),
      ev("fallback_used", "a", 90),
      ev("model_called", "a", 100, { model_name: "qwen2.5:0.5b" }),
    ]);
    expect(spans.byNode.get("a")!.map((s) => [s.status, s.endUs === null])).toEqual([
      ["failed", false], ["failed", false], ["running", true],
    ]);
  });

  it("matches parallel tool calls by name and records reused and rejected calls", () => {
    const spans = buildCallSpans([
      ev("tool_called", "a", 0, { tool_name: "search" }),
      ev("tool_called", "a", 1, { tool_name: "calculator" }),
      ev("tool_failed", "a", 5, { tool_name: "calculator" }),
      ev("tool_completed", "a", 9, { tool_name: "search" }),
      ev("tool_receipt_reused", "a", 10, { tool_name: "create_ticket" }),
      ev("tool_request_rejected", "a", 11, { tool_name: "shell" }),
    ]);
    expect(spans.byNode.get("a")!.map((s) => `${s.name}:${s.status}`)).toEqual([
      "search:completed", "calculator:failed", "create_ticket:reused", "shell:rejected",
    ]);
  });

  it("places a completed call from its latency when the opening event is missing", () => {
    const [span] = buildCallSpans([ev("model_completed", "a", 500, { model_name: "m", latency_ms: 200 })]).byNode.get("a")!;
    expect((span.endUs! - span.startUs) / 1000).toBe(200);
  });
});
