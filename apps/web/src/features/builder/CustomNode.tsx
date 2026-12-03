import { Handle, Position, useUpdateNodeInternals, type NodeProps } from "@xyflow/react";
import { RotateCcw, Wrench } from "lucide-react";
import { memo, useEffect } from "react";

import { STATE_TONES, StatusDot, type ExecState } from "@/components/ui/status";
import { cn } from "@/lib/utils";
import type { WorkflowNodeType } from "@/types";

import type { BuilderNode } from "./graph";
import { NODE_META } from "./nodeMeta";

/** Canvas state from the live phase plus retry/recovery details (Phase 32). */
function visualState(phase: string | undefined, retries: number, starts: number): { state: ExecState; label: string } | null {
  if (!phase) return null;
  switch (phase) {
    case "running": return retries > 0 ? { state: "retrying", label: `retry ${retries}` } : starts > 1 ? { state: "recovered", label: "resuming" } : { state: "running", label: "running" };
    case "completed": return starts > 1 ? { state: "recovered", label: "recovered" } : { state: "completed", label: "completed" };
    case "reused": return { state: "recovered", label: "checkpoint" };
    case "failed": return { state: "failed", label: "failed" };
    case "skipped": return { state: "skipped", label: "skipped" };
    case "cancelled": return { state: "cancelled", label: "cancelled" };
    case "needs_reconciliation": return { state: "reconciliation", label: "reconcile" };
    case "waiting": case "not_run": return { state: "waiting", label: phase.replace("_", " ") };
    default: return { state: "idle", label: phase };
  }
}

function summary(type: WorkflowNodeType, c: Record<string, unknown>): string | null {
  if (type === "agent") {
    const tools = Array.isArray(c.allowedTools) ? c.allowedTools.length : 0;
    // A pinned model (`model`) overrides the policy, so show what will be called.
    const model = typeof c.model === "string" && c.model ? c.model : String(c.modelPolicy ?? "adaptive");
    // Only executionMode "tools" runs the agent loop (worker/engine/agent_loop.py).
    const loop = c.executionMode === "tools";
    return `${model}${tools ? ` · ${tools} tool${tools > 1 ? "s" : ""}` : ""}${loop ? " · loop" : ""}`;
  }
  if (type === "tool") return c.toolName ? String(c.toolName) : "choose a tool";
  if (type === "input") return c.inputKey ? `key: ${String(c.inputKey)}` : "run input";
  if (type === "output") return c.outputKey ? `key: ${String(c.outputKey)}` : "final result";
  return null;
}

export const CustomNode = memo(function CustomNode({ id, type, data, selected }: NodeProps<BuilderNode>) {
  const nodeType = type as WorkflowNodeType;
  const meta = NODE_META[nodeType];
  const Icon = meta.icon;
  const config = data.config as Record<string, unknown>;
  const label = (config.label as string) || meta.label;
  const showTarget = nodeType !== "input";
  const showSource = nodeType !== "output";
  const branches = nodeType === "router" ? (data.config.branches ?? []) : [];
  // React Flow measures handle positions per handle id. Renaming or adding a
  // branch can leave the node's size unchanged, so without this the renamed
  // handle has no measured bounds and cannot start a connection.
  const updateNodeInternals = useUpdateNodeInternals();
  const handleKey = branches.map((b) => b.id).join("\u0000");
  useEffect(() => {
    updateNodeInternals(id);
  }, [handleKey, id, updateNodeInternals]);
  const run = data.run;
  const vis = visualState(data.runStatus, run?.retries ?? 0, run?.starts ?? 0);
  const tone = vis ? STATE_TONES[vis.state] : null;
  const sub = summary(nodeType, config);

  return (
    <div
      data-state={vis?.state}
      className={cn(
        "group relative min-w-[188px] max-w-[240px] rounded-xl border bg-surface/95 shadow-e2 backdrop-blur transition-[border-color,box-shadow,opacity] duration-base",
        selected ? "border-violet/70 shadow-glow" : "border-border hover:border-border-strong",
        vis?.state === "running" && "border-violet/60 shadow-glow",
        vis?.state === "retrying" && "border-warning/60",
        vis?.state === "recovered" && "border-cyan/60 shadow-glow-cyan",
        vis?.state === "failed" && "border-destructive/60",
        vis?.state === "reconciliation" && "border-warning/60",
        vis?.state === "skipped" && "opacity-45",
      )}
    >
      {showTarget && <Handle type="target" position={Position.Left} className="!size-2.5 !border-2 !border-surface !bg-border-strong" />}
      <div className="flex items-center gap-2.5 px-3 py-2.5">
        <span className={cn("flex size-7 shrink-0 items-center justify-center rounded-lg ring-1 ring-inset", meta.chip)}>
          <Icon className="size-3.5" aria-hidden="true" />
        </span>
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="truncate text-[13px] font-medium leading-tight text-foreground">{label}</span>
          <span className="truncate font-mono text-[10px] leading-tight text-subtle">{sub ?? meta.label.toLowerCase()}</span>
        </div>
      </div>
      {(vis || run?.activeTool || (run && run.toolCalls > 0)) && (
        <div className="flex items-center gap-1.5 border-t border-border/70 px-3 py-1.5">
          {vis && tone && (
            <span
              data-testid="node-status"
              data-status={data.runStatus}
              className={cn("inline-flex items-center gap-1.5 rounded-full px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide", tone.bg, tone.text)}
            >
              <StatusDot state={vis.state} className="size-1.5" />
              {vis.label}
            </span>
          )}
          {run && run.retries > 0 && vis?.state !== "retrying" && (
            <span className="inline-flex items-center gap-0.5 font-mono text-[10px] text-warning" title={`${run.retries} retries`}><RotateCcw className="size-2.5" />{run.retries}</span>
          )}
          {run && run.toolCalls > 0 && (
            <span className={cn("ml-auto inline-flex items-center gap-1 rounded-md px-1 font-mono text-[10px]", run.activeTool ? "bg-amber-500/15 text-amber-300" : "text-subtle")}
                  title={run.activeTool ? `calling ${run.activeTool}` : `${run.toolCalls} tool calls`}>
              <Wrench className={cn("size-2.5", run.activeTool && "animate-spin-slow")} />
              {run.activeTool ?? run.toolCalls}
            </span>
          )}
          {run?.latencyMs != null && !run.activeTool && !(run.toolCalls > 0) && (
            <span className="ml-auto font-mono text-[10px] text-subtle">{run.latencyMs >= 1000 ? `${(run.latencyMs / 1000).toFixed(1)}s` : `${run.latencyMs}ms`}</span>
          )}
        </div>
      )}
      {showSource && branches.length === 0 && <Handle type="source" position={Position.Right} className="!size-2.5 !border-2 !border-surface !bg-border-strong" />}
      {branches.length > 0 && (
        // One output handle per branch; edges remember which branch they leave from.
        <div className="flex flex-col items-end gap-1 border-t border-border/70 px-3 py-1.5">
          {branches.map((b) => (
            <div key={b.id} className="relative pr-1 font-mono text-[10px] text-muted-foreground">
              {b.label || b.id}
              {data.config.default === b.id && <span className="text-subtle"> · default</span>}
              <Handle id={b.id} type="source" position={Position.Right} className="!-right-[17px] !size-2.5 !border-2 !border-surface !bg-pink-400" />
            </div>
          ))}
        </div>
      )}
      {vis?.state === "running" && (
        <span aria-hidden="true" className="pointer-events-none absolute -inset-px rounded-xl ring-1 ring-violet/40 animate-pulse" />
      )}
    </div>
  );
});
