import { X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { branchEvaluations, type NodeRunState, type ToolCall } from "@/lib/runTrace";
import { cn } from "@/lib/utils";
import { formatCost } from "@/lib/format";

import { MediaOutputView, StepFiles } from "./MediaOutputView";

const TOOL_TONE: Record<ToolCall["status"], string> = {
  running: "text-accent-foreground",
  completed: "text-success",
  reused: "text-success",
  failed: "text-destructive",
  rejected: "text-destructive",
  needs_reconciliation: "text-warning",
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-3 py-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="break-all text-right font-mono">{children}</span>
    </div>
  );
}

/** Everything the trace says about one node: attempts, models, tools, branches. */
export function NodeDetailPanel({ state, onClose, output }: {
  state: NodeRunState;
  onClose: () => void;
  /** The step's checkpointed output, when known (multimodal steps render it). */
  output?: unknown;
}) {
  const s = state;
  return (
    <aside className="panel flex w-full shrink-0 animate-slide-in-right flex-col gap-3 overflow-auto p-4 lg:w-96"
           data-testid="node-detail">
      <div className="flex items-center justify-between">
        <span className="font-mono text-sm font-medium">{s.nodeId}</span>
        <Button size="icon" variant="ghost" onClick={onClose} title="Close">
          <X className="h-4 w-4" />
        </Button>
      </div>
      <div className="flex flex-col divide-y divide-border">
        <Row label="state">{s.phase.replace("_", " ")}</Row>
        {s.starts > 1 && <Row label="started">{s.starts}× (restarted after an interruption)</Row>}
        {s.latencyMs != null && <Row label="latency">{s.latencyMs} ms</Row>}
        {s.models.length > 0 && <Row label="model">{s.models.join(", ")}</Row>}
        {s.routing && (
          <Row label="routing">
            {s.routing.policy} → {s.routing.selected}
            {s.routing.reason && <div className="text-muted-foreground">{s.routing.reason}</div>}
          </Row>
        )}
        {s.fallbackModel && (
          <Row label="fallback">
            {s.fallbackModel}
            {s.fallbackReason && <div className="text-muted-foreground">{s.fallbackReason}</div>}
          </Row>
        )}
        {s.retries > 0 && <Row label="retries">{s.retries}{s.lastRetryReason ? ` · ${s.lastRetryReason}` : ""}</Row>}
        {s.modelCalls > 0 && (
          <Row label="usage">
            {s.inputTokens}/{s.outputTokens} tok · {formatCost(s.costUsd, s.costKind)}
          </Row>
        )}
        {s.skipReason && <Row label="skipped">{s.skipReason}</Row>}
        {s.error && (
          <Row label="error">
            <span className="text-destructive">{s.error}</span>
          </Row>
        )}
      </div>

      {s.media?.processor && s.models.length === 0 && (
        <div className="flex justify-between gap-3 text-xs">
          <span className="text-muted-foreground">processor</span>
          <span className="break-all text-right font-mono">{s.media.processor}</span>
        </div>
      )}
      {s.media?.switchedTo === "byok" && (
        <p className="rounded-lg border border-warning/40 bg-warning/[0.06] px-2.5 py-2 text-2xs leading-relaxed text-muted-foreground">
          <span className="font-medium text-warning">Ran on your own provider key.</span> Hosted quota or capability ran out and this step is in
          auto mode on a key you allowed. Your provider bills these calls; the figure here is an estimate.
        </p>
      )}
      <MediaOutputView output={output} files={s.media?.files} />
      {/* A media step with files but no stored output yet (still running, or failed). */}
      {output === undefined && s.media && s.media.files.length > 0 && <StepFiles files={s.media.files} />}

      {s.branch && (
        <div>
          <span className="text-xs text-muted-foreground">Branch decision</span>
          <ul className="mt-1 flex flex-col gap-0.5 font-mono text-xs">
            {branchEvaluations(s.branch).map(([k, v]) => (
              <li key={k} className={cn(s.branch!.selected.includes(k) ? "text-success" : "text-muted-foreground")}>
                {s.branch!.selected.includes(k) ? "→" : "·"} {k}: condition {v ? "true" : "false"}
              </li>
            ))}
            {s.branch.defaultUsed && <li className="text-success">→ default branch (no condition matched)</li>}
          </ul>
        </div>
      )}

      {s.agentSteps.length > 0 && (
        <div>
          <span className="text-xs text-muted-foreground">Agent steps</span>
          <ol className="mt-1 flex flex-col gap-0.5 font-mono text-xs">
            {s.agentSteps.map((step, i) => (
              <li key={i}>
                {step.iteration}. {step.decision === "tool_calls" ? `call ${step.tools.join(", ")}`
                  : step.decision === "final" ? `final answer${step.forced ? " (limit reached)" : ""}`
                  : step.decision.replace("_", " ")}
              </li>
            ))}
          </ol>
        </div>
      )}

      {s.toolCalls.length > 0 && (
        <div>
          <span className="text-xs text-muted-foreground">Tool calls</span>
          <ul className="mt-1 flex flex-col gap-0.5 font-mono text-xs">
            {s.toolCalls.map((c, i) => (
              <li key={i} className="flex justify-between gap-2">
                <span>
                  {c.callIndex != null && <span className="text-muted-foreground">#{c.callIndex} </span>}
                  {c.tool}
                </span>
                <span className={TOOL_TONE[c.status]} title={c.error}>
                  {c.status.replace("_", " ")}
                  {c.latencyMs ? ` · ${c.latencyMs} ms` : ""}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </aside>
  );
}
