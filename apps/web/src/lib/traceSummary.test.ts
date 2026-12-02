import { describe, expect, it } from "vitest";

import type { TraceEvent } from "@/types";

import { agentSummary } from "./traceSummary";

const ev = (event_type: string, metadata_json: Record<string, unknown>): TraceEvent =>
  ({ event_type, metadata_json }) as unknown as TraceEvent;

describe("agentSummary", () => {
  it("describes agent decisions", () => {
    expect(agentSummary(ev("agent_step", { iteration: 1, decision: "tool_calls", tools: ["kb_search"] })))
      .toBe("step 1 → call kb_search");
    expect(agentSummary(ev("agent_step", { iteration: 3, decision: "final", forced: true })))
      .toBe("step 3 → final answer (limit reached)");
  });

  it("labels agent tool calls by logical index but not plain tool nodes", () => {
    expect(agentSummary(ev("tool_called", { call_index: 2, agent_call: true }))).toBe("call #2");
    expect(agentSummary(ev("tool_called", { call_index: 0 }))).toBeNull();
    expect(agentSummary(ev("tool_request_rejected", { call_index: 1, policy: true })))
      .toBe("call #1 rejected (not allowed)");
  });

  it("annotates model calls made inside an agent loop only", () => {
    expect(agentSummary(ev("model_completed", { iteration: 2, tool_requests: ["order_lookup"] })))
      .toBe("agent step 2 → requests order_lookup");
    expect(agentSummary(ev("model_completed", {}))).toBeNull();
  });
});

describe("routing decisions", () => {
  const ev = (meta: Record<string, unknown>) =>
    ({ event_type: "routing_decision", metadata_json: meta }) as unknown as TraceEvent;

  it("names the policy, the pick and why", () => {
    expect(
      agentSummary(ev({ policy: "ucb1", selected_model: "qwen2.5:3b", reason: "UCB (explore): highest exploration-adjusted reward" })),
    ).toBe("routing: ucb1 → qwen2.5:3b (explore)");
    expect(agentSummary(ev({ policy: "rule", selected_model: "m", reason: "rule: #1 matched" }))).toBe(
      "routing: rule → m (rule)",
    );
    expect(
      agentSummary(
        ev({ policy: "ucb1", selected_model: "b", reason: "UCB (exploit): x (skipped unavailable: a)" }),
      ),
    ).toBe("routing: ucb1 → b (exploit, skipped an unavailable model)");
    expect(agentSummary(ev({ policy: "ucb1", selected_model: "a", reason: "recovered: reusing the recorded decision" }))).toBe(
      "routing: ucb1 → a (recovered)",
    );
  });
});

