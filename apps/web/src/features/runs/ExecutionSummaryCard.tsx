import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { ExecutionSummary } from "@/lib/runTrace";
import { formatCost } from "@/lib/format";

const ms = (v: number | null) => (v == null ? "—" : v >= 10_000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`);

function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="flex flex-col" title={hint}>
      <span className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</span>
      <span className="font-mono text-sm">{value}</span>
    </div>
  );
}

/** Runtime statistics derived from the trace (and the run record once final). */
export function ExecutionSummaryCard({ summary }: { summary: ExecutionSummary }) {
  const n = summary.nodes;
  const nodeParts = [
    n.completed && `${n.completed} completed`,
    n.reused && `${n.reused} reused`,
    n.running && `${n.running} running`,
    n.failed && `${n.failed} failed`,
    n.skipped && `${n.skipped} skipped`,
    n.cancelled && `${n.cancelled} cancelled`,
    n.needs_reconciliation && `${n.needs_reconciliation} awaiting reconciliation`,
  ].filter(Boolean);
  return (
    <Card data-testid="execution-summary">
      <CardHeader>
        <CardTitle>Execution summary</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
          <Stat label="Wall time" value={ms(summary.wallMs)} />
          <Stat label="Queue wait" value={ms(summary.queueWaitMs)} hint="created → first worker start" />
          <Stat label="Peak parallel" value={summary.peakParallel || "—"} hint="most nodes executing at once" />
          <Stat
            label="Parallelism"
            value={summary.parallelism == null ? "—" : `${summary.parallelism.toFixed(2)}×`}
            hint="total node time ÷ wall time; above 1 means branches overlapped"
          />
          <Stat label="Model calls" value={summary.modelCalls} />
          <Stat label="Tool calls" value={`${summary.toolCalls}${summary.toolFailures ? ` (${summary.toolFailures} failed)` : ""}`} />
          <Stat label="Agent steps" value={summary.agentSteps} />
          <Stat label="Rejected tools" value={summary.rejectedToolRequests} hint="agent requests outside its allowlist" />
          <Stat label="Retries" value={summary.retries} />
          <Stat label="Fallbacks" value={summary.fallbacks} />
          <Stat label="Recoveries" value={summary.recoveries} hint="worker takeovers after a lost lease" />
          <Stat
            label="Reused"
            value={`${summary.checkpointsReused} ckpt / ${summary.receiptsReused} receipts`}
            hint="work not repeated after recovery"
          />
        </div>
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted-foreground">
          <span>Nodes: {nodeParts.length ? nodeParts.join(", ") : "none yet"}</span>
          <span>
            Tokens: {summary.inputTokens} in / {summary.outputTokens} out · {formatCost(summary.costUsd, summary.costKind)}
          </span>
          {summary.byModel.length > 0 && (
            <span>
              By model:{" "}
              {summary.byModel.map((m) => `${m.model} ×${m.calls} (${m.tokens} tok)`).join(", ")}
            </span>
          )}
          {summary.slowest.length > 0 && (
            <span>Slowest: {summary.slowest.map((s) => `${s.nodeId} ${ms(s.ms)}`).join(", ")}</span>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
