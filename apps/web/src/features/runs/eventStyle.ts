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

/** Events from multimodal steps (artifacts, documents, speech, retrieval). */
export const MEDIA_EVENTS = new Set([
  "artifact_loaded",
  "document_processed",
  "transcription_completed",
  "artifact_indexed",
  "retrieval_completed",
]);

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
  models: (t) =>
    t.startsWith("model_") || t === "routing_decision" || t === "fallback_used" || t === "retry_scheduled" ||
    t === "capability_filtered" || t === "resource_switched",
  media: (t) => MEDIA_EVENTS.has(t),
  tools: (t) => t.startsWith("tool_") || t === "agent_step" || t === "agent_resumed",
  control: (t) => t === "branch_selected" || t === "node_skipped" || t.startsWith("run_") || t.startsWith("budget_"),
};

/**
 * What kind of thing an event is, for the coloured tag in timelines.
 * `cls` sets --kind (index.css); `dir` marks a request (out) or a response
 * (in) so model and tool calls read as pairs.
 */
export interface EventKind { tag: string; cls: string; dir?: "out" | "in" }

export function eventKind(t: string): EventKind {
  switch (t) {
    case "model_called": return { tag: "MODEL", cls: "kind-agent", dir: "out" };
    case "model_completed": return { tag: "MODEL", cls: "kind-agent", dir: "in" };
    case "tool_called": return { tag: "TOOL", cls: "kind-tool", dir: "out" };
    case "tool_completed": return { tag: "TOOL", cls: "kind-tool", dir: "in" };
    case "tool_failed": return { tag: "TOOL", cls: "kind-bad", dir: "in" };
    case "tool_request_rejected": return { tag: "GUARD", cls: "kind-bad" };
    case "tool_receipt_reused": return { tag: "RECEIPT", cls: "kind-recover" };
    case "tool_reconciliation_required":
    case "run_needs_reconciliation": return { tag: "RECON", cls: "kind-warn" };
    case "routing_decision":
    case "branch_selected": return { tag: "ROUTE", cls: "kind-router" };
    case "retry_scheduled": return { tag: "RETRY", cls: "kind-warn" };
    case "fallback_used": return { tag: "FALLBK", cls: "kind-warn" };
    case "checkpoint_reused": return { tag: "CKPT", cls: "kind-recover" };
    case "run_recovered":
    case "agent_resumed": return { tag: "RECOVER", cls: "kind-recover" };
    case "run_cancelled": return { tag: "CANCEL", cls: "kind-run" };
    case "node_skipped": return { tag: "SKIP", cls: "kind-run" };
    case "budget_warning": return { tag: "BUDGET", cls: "kind-warn" };
    case "capability_filtered": return { tag: "CAPS", cls: "kind-router" };
    case "resource_switched": return { tag: "SWITCH", cls: "kind-warn" };
    case "artifact_loaded": return { tag: "FILE", cls: "kind-media" };
    case "document_processed": return { tag: "DOC", cls: "kind-media" };
    case "transcription_completed": return { tag: "SPEECH", cls: "kind-media" };
    case "artifact_indexed": return { tag: "INDEX", cls: "kind-media" };
    case "retrieval_completed": return { tag: "SEARCH", cls: "kind-media" };
  }
  if (t.endsWith("_exceeded")) return { tag: "BUDGET", cls: "kind-bad" };
  if (t.endsWith("_failed")) return { tag: "ERROR", cls: "kind-bad" };
  if (t.startsWith("agent_")) return { tag: "AGENT", cls: "kind-agent" };
  if (t.startsWith("node_")) return { tag: "NODE", cls: "kind-output" };
  if (t.startsWith("run_")) return { tag: "RUN", cls: "kind-run" };
  return { tag: "EVENT", cls: "kind-run" };
}
