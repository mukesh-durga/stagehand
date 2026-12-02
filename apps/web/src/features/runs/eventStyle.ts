/** Badge colour for a trace event type (run page, live panel). */
export function eventBadgeVariant(eventType: string) {
  if (eventType.endsWith("_failed") || eventType.endsWith("_exceeded")) return "destructive" as const;
  if (
    eventType === "run_needs_reconciliation" ||
    eventType === "tool_reconciliation_required" ||
    eventType === "tool_request_rejected"
  )
    return "destructive" as const;
  if (eventType.endsWith("_completed") || eventType === "tool_receipt_reused") return "success" as const;
  if (
    eventType === "budget_warning" ||
    eventType === "checkpoint_reused" ||
    eventType === "retry_scheduled" ||
    eventType === "fallback_used" ||
    eventType === "node_skipped" ||
    eventType === "run_cancelled"
  )
    return "muted" as const;
  return "default" as const;
}

/** Filter groups for the trace timeline. */
export const EVENT_GROUPS: Record<string, (t: string) => boolean> = {
  all: () => true,
  problems: (t) =>
    t.endsWith("_failed") ||
    t.endsWith("_exceeded") ||
    t === "retry_scheduled" ||
    t === "fallback_used" ||
    t === "budget_warning" ||
    t === "run_cancelled" ||
    t.includes("reconciliation") ||
    t === "tool_request_rejected",
  nodes: (t) => t.startsWith("node_") || t === "checkpoint_reused",
  models: (t) => t.startsWith("model_") || t === "routing_decision" || t === "fallback_used" || t === "retry_scheduled",
  tools: (t) => t.startsWith("tool_") || t === "agent_step" || t === "agent_resumed",
  control: (t) => t === "branch_selected" || t === "node_skipped" || t.startsWith("run_") || t.startsWith("budget_"),
};
