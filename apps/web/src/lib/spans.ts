/**
 * Call spans for the run waterfall: one span per model call and per tool
 * call, with a start and an end, derived from trace events alone.
 *
 * The engine emits `model_called` / `model_completed` and `tool_called` /
 * `tool_completed` | `tool_failed`. There is no "model failed" event: an
 * attempt that fails is followed by `retry_scheduled`, `fallback_used` or
 * `node_failed`, so an open model span is closed, as failed, by the next of
 * those for its node (or by the node's next `model_called`).
 */
import type { TraceEvent } from "@/types";

import { timestampMicros } from "./runTrace";

export type SpanKind = "model" | "tool";
export type SpanStatus = "running" | "completed" | "failed" | "reused" | "rejected";

export interface CallSpan {
  /** event_id of the event that opened the span. */
  id: string;
  nodeId: string;
  kind: SpanKind;
  /** Model name or tool name. */
  name: string;
  startUs: number;
  /** null while the call is still in flight. */
  endUs: number | null;
  status: SpanStatus;
  tokens: number;
  /** The event to open in the detail panel (the closing event when there is one). */
  event: TraceEvent;
}

export interface SpanIndex {
  /** Spans per node id, in start order. */
  byNode: ReadonlyMap<string, readonly CallSpan[]>;
  /** Node type per node id, where an event carried it. */
  nodeType: ReadonlyMap<string, string>;
  total: number;
}

const CLOSES_MODEL_AS_FAILED = new Set(["retry_scheduled", "fallback_used", "node_failed", "node_completed", "run_cancelled"]);

export function buildCallSpans(events: readonly TraceEvent[]): SpanIndex {
  const byNode = new Map<string, CallSpan[]>();
  const nodeType = new Map<string, string>();
  const openModel = new Map<string, CallSpan>();
  const openTools = new Map<string, CallSpan[]>();
  let total = 0;

  const push = (span: CallSpan) => {
    let list = byNode.get(span.nodeId);
    if (!list) byNode.set(span.nodeId, (list = []));
    list.push(span);
    total += 1;
    return span;
  };

  for (const e of events) {
    const node = e.node_id;
    if (!node) continue;
    const type = e.metadata_json?.node_type;
    if (typeof type === "string" && !nodeType.has(node)) nodeType.set(node, type);
    const t = timestampMicros(e.timestamp);

    switch (e.event_type) {
      case "model_called": {
        const prev = openModel.get(node);
        if (prev) { prev.endUs = t; prev.status = "failed"; }
        openModel.set(node, push({ id: e.event_id, nodeId: node, kind: "model", name: e.model_name, startUs: t, endUs: null, status: "running", tokens: 0, event: e }));
        break;
      }
      case "model_completed": {
        const open = openModel.get(node);
        const tokens = e.input_tokens + e.output_tokens;
        if (open) {
          open.endUs = t; open.status = "completed"; open.tokens = tokens; open.event = e;
          if (e.model_name) open.name = e.model_name;
          openModel.delete(node);
        } else {
          // The opening event is not in this view (a capped or partial trace): place the span from its latency.
          push({ id: e.event_id, nodeId: node, kind: "model", name: e.model_name, startUs: t - e.latency_ms * 1000, endUs: t, status: "completed", tokens, event: e });
        }
        break;
      }
      case "tool_called": {
        const span = push({ id: e.event_id, nodeId: node, kind: "tool", name: e.tool_name, startUs: t, endUs: null, status: "running", tokens: 0, event: e });
        const list = openTools.get(node) ?? [];
        list.push(span);
        openTools.set(node, list);
        break;
      }
      case "tool_completed":
      case "tool_failed": {
        const list = openTools.get(node) ?? [];
        const i = list.findIndex((s) => s.name === e.tool_name);
        const status: SpanStatus = e.event_type === "tool_failed" ? "failed" : "completed";
        if (i >= 0) {
          const [open] = list.splice(i, 1);
          open.endUs = t; open.status = status; open.event = e;
        } else {
          push({ id: e.event_id, nodeId: node, kind: "tool", name: e.tool_name, startUs: t - e.latency_ms * 1000, endUs: t, status, tokens: 0, event: e });
        }
        break;
      }
      case "tool_receipt_reused":
        push({ id: e.event_id, nodeId: node, kind: "tool", name: e.tool_name, startUs: t, endUs: t, status: "reused", tokens: 0, event: e });
        break;
      case "tool_request_rejected":
        push({ id: e.event_id, nodeId: node, kind: "tool", name: e.tool_name, startUs: t, endUs: t, status: "rejected", tokens: 0, event: e });
        break;
      default:
        if (CLOSES_MODEL_AS_FAILED.has(e.event_type)) {
          const open = openModel.get(node);
          if (open) {
            open.endUs = t; open.status = "failed";
            openModel.delete(node);
          }
        }
    }
  }
  return { byNode, nodeType, total };
}
