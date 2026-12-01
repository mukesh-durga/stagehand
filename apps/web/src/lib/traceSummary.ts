import type { TraceEvent } from "@/types";

type Meta = Record<string, unknown>;

/**
 * One-line, human-readable summary of what happened inside an agent node:
 * which step the model took and which logical tool call an event belongs to.
 * Returns null for events that need no extra summary.
 */
export function agentSummary(e: TraceEvent): string | null {
  const m = (e.metadata_json ?? {}) as Meta;
  switch (e.event_type) {
    case "agent_step": {
      const step = `step ${m.iteration ?? "?"}`;
      if (m.decision === "tool_calls") {
        const tools = Array.isArray(m.tools) ? (m.tools as string[]).join(", ") : "";
        return `${step} → call ${tools}`;
      }
      if (m.decision === "final") return `${step} → final answer${m.forced ? " (limit reached)" : ""}`;
      if (m.decision === "invalid_action") return `${step} → invalid action, asked to correct`;
      return step;
    }
    case "agent_resumed":
      return `resumed at step ${m.iteration ?? 0} after ${m.tool_calls ?? 0} tool call(s)`;
    case "tool_request_rejected":
      return `call #${m.call_index ?? "?"} rejected${m.policy ? " (not allowed)" : ""}`;
    case "model_called":
    case "model_completed":
      if (typeof m.iteration === "number") {
        const req = Array.isArray(m.tool_requests) && m.tool_requests.length
          ? ` → requests ${(m.tool_requests as string[]).join(", ")}`
          : "";
        return `agent step ${m.iteration}${req}`;
      }
      return null;
    case "tool_called":
    case "tool_completed":
      return m.agent_call ? `call #${m.call_index ?? 0}` : null;
    default:
      return null;
  }
}
