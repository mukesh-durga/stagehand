import { memo, useMemo } from "react";

import { Badge, type BadgeVariant } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { timestampMicros, type NodeStates } from "@/lib/runTrace";
import type { TraceEvent } from "@/types";
import { formatCost, eventCostKind } from "@/lib/format";

/** Rows shown per table; the timeline has everything. */
const MAX_ROWS = 150;

const MODEL_EVENTS = new Set(["model_completed", "model_failed", "fallback_used"]);
const TOOL_EVENTS: Record<string, { label: string; variant: BadgeVariant }> = {
  tool_completed: { label: "completed", variant: "success" },
  tool_failed: { label: "failed", variant: "destructive" },
  tool_receipt_reused: { label: "receipt reused", variant: "cyan" },
  tool_request_rejected: { label: "rejected", variant: "warning" },
  tool_reconciliation_required: { label: "reconcile", variant: "warning" },
};

const offset = (e: TraceEvent, start: number | null) =>
  start == null ? "" : `+${((timestampMicros(e.timestamp) - start) / 1e6).toFixed(2)}s`;
const ms = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v} ms`);

/**
 * Model call history and tool invocations, one row per call, with the reason
 * the router gave for the model and the status each tool call ended in.
 */
export const CallsPanel = memo(function CallsPanel({ events, states, runStart, onSelectEvent }: {
  events: readonly TraceEvent[]; states: NodeStates; runStart: number | null; onSelectEvent: (e: TraceEvent) => void;
}) {
  const { models, tools, modelTotal, toolTotal } = useMemo(() => {
    const m: TraceEvent[] = [], t: TraceEvent[] = [];
    for (const e of events) {
      if (MODEL_EVENTS.has(e.event_type)) m.push(e);
      else if (e.event_type in TOOL_EVENTS) t.push(e);
    }
    return { models: m.slice(-MAX_ROWS), tools: t.slice(-MAX_ROWS), modelTotal: m.length, toolTotal: t.length };
  }, [events]);

  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2" data-testid="calls-panel">
      <Card>
        <CardHeader>
          <CardTitle>Model calls ({modelTotal})</CardTitle>
          <CardDescription>Which model answered each step, what it cost, and why the router picked it.</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {models.length === 0 ? (
            <p className="px-5 pb-5 text-sm text-subtle">No model calls in this run.</p>
          ) : (
            <div className="max-h-[360px] overflow-auto" tabIndex={0}>
              <Table>
                <THead>
                  <TR><TH>At</TH><TH>Node</TH><TH>Model</TH><TH className="text-right">Tokens in/out</TH><TH className="text-right">Cost</TH><TH className="text-right">Latency</TH></TR>
                </THead>
                <TBody>
                  {models.map((e) => {
                    const why = states[e.node_id]?.routing;
                    const failed = e.event_type !== "model_completed";
                    return (
                      <TR key={e.event_id} className="cursor-pointer" onClick={() => onSelectEvent(e)}>
                        <TD className="font-mono text-2xs text-subtle">{offset(e, runStart)}</TD>
                        <TD className="font-mono text-xs">{e.node_id}</TD>
                        <TD>
                          <div className="flex flex-col">
                            <span className="flex items-center gap-1.5 font-mono text-xs">
                              {e.model_name || "—"}
                              {failed && <Badge variant={e.event_type === "fallback_used" ? "warning" : "destructive"}>{e.event_type === "fallback_used" ? "fallback" : "failed"}</Badge>}
                            </span>
                            {why && why.selected === e.model_name && why.reason && (
                              <span className="max-w-[260px] truncate text-2xs text-subtle" title={why.reason}>{why.policy}: {why.reason}</span>
                            )}
                          </div>
                        </TD>
                        <TD className="text-right font-mono text-xs tabular-nums">{e.input_tokens}/{e.output_tokens}</TD>
                        <TD className="text-right font-mono text-xs tabular-nums">{formatCost(e.estimated_cost_usd, eventCostKind(e))}</TD>
                        <TD className="text-right font-mono text-xs tabular-nums">{e.latency_ms ? ms(e.latency_ms) : "—"}</TD>
                      </TR>
                    );
                  })}
                </TBody>
              </Table>
              {modelTotal > models.length && <p className="px-5 py-2 text-2xs text-subtle">Showing the last {models.length}; the trace timeline has all {modelTotal}.</p>}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Tool invocations ({toolTotal})</CardTitle>
          <CardDescription>Each call checked against the node allowlist and schema; side effects are keyed by idempotency receipts.</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {tools.length === 0 ? (
            <p className="px-5 pb-5 text-sm text-subtle">No tool calls in this run.</p>
          ) : (
            <div className="max-h-[360px] overflow-auto" tabIndex={0}>
              <Table>
                <THead>
                  <TR><TH>At</TH><TH>Node</TH><TH>Tool</TH><TH>Outcome</TH><TH className="text-right">Latency</TH></TR>
                </THead>
                <TBody>
                  {tools.map((e) => {
                    const o = TOOL_EVENTS[e.event_type];
                    return (
                      <TR key={e.event_id} className="cursor-pointer" onClick={() => onSelectEvent(e)}>
                        <TD className="font-mono text-2xs text-subtle">{offset(e, runStart)}</TD>
                        <TD className="font-mono text-xs">{e.node_id}</TD>
                        <TD>
                          <span className="font-mono text-xs">{e.tool_name || "—"}</span>
                        </TD>
                        {/* The error stays in the tooltip and the event detail, so it is not repeated on the page. */}
                        <TD><Badge variant={o.variant} title={e.error_message || undefined}>{o.label}</Badge></TD>
                        <TD className="text-right font-mono text-xs tabular-nums">{e.latency_ms ? ms(e.latency_ms) : "—"}</TD>
                      </TR>
                    );
                  })}
                </TBody>
              </Table>
              {toolTotal > tools.length && <p className="px-5 py-2 text-2xs text-subtle">Showing the last {tools.length}; the trace timeline has all {toolTotal}.</p>}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
});
