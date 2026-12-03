import { Handle, Position, useStore, useUpdateNodeInternals, type NodeProps } from "@xyflow/react";
import { ArrowRightLeft, Check, RotateCcw, Split, Wrench } from "lucide-react";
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
  if (type === "router") return c.mode ? String(c.mode) : "conditional branches";
  return null;
}

const ms = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${v}ms`);

/**
 * A canvas node: a typed header (kind and position in the graph), the node's
 * name and what it will do, and during a run a status row driven by real
 * trace events: phase, retries, the model a policy chose, a fallback model,
 * and the tool being called right now.
 */
export const CustomNode = memo(function CustomNode({ id, type, data, selected }: NodeProps<BuilderNode>) {
  const nodeType = type as WorkflowNodeType;
  const meta = NODE_META[nodeType];
  const Icon = meta.icon;
  const config = data.config as Record<string, unknown>;
  const label = (config.label as string) || meta.label;
  const showTarget = nodeType !== "input";
  const showSource = nodeType !== "output";
  const branches = nodeType === "router" ? (data.config.branches ?? []) : [];
  // Position in the graph, shown as "02" in the header. A number selector: the
  // node re-renders only when its own index changes.
  const index = useStore((s) => s.nodes.findIndex((n) => n.id === id));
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
  const state = vis?.state;
  const handle = "!size-[11px] !border-2 !border-surface-raised !bg-kind";

  return (
    <div
      data-state={state}
      className={cn(
        meta.kind,
        "group relative min-w-[192px] max-w-[248px] rounded-[13px] border bg-surface-raised/95 shadow-e2 backdrop-blur",
        "transition-[border-color,box-shadow,opacity,transform] duration-base ease-out",
        selected ? "border-kind/90 shadow-glow-kind" : "border-kind/30 hover:border-kind/60",
        state === "running" && "border-kind/80 shadow-glow-kind",
        state === "retrying" && "border-warning/70",
        state === "recovered" && "border-cyan/60 shadow-glow-cyan",
        state === "failed" && "border-destructive/70",
        state === "reconciliation" && "border-warning/70",
        (state === "skipped" || state === "cancelled") && "opacity-45",
      )}
    >
      {showTarget && <Handle type="target" position={Position.Left} className={handle} />}

      {/* typed header: kind, live mark, index */}
      <div className="flex items-center gap-1.5 rounded-t-xl border-b border-kind/20 bg-kind/[0.11] px-3 py-1">
        <span className="font-mono text-[9.5px] font-medium uppercase tracking-[0.14em] text-kind">{meta.label}</span>
        {state === "completed" && <Check className="size-3 animate-pop-in text-success" strokeWidth={3.5} aria-hidden="true" />}
        <span className="ml-auto font-mono text-[9.5px] tabular-nums text-kind/70">{String(index + 1).padStart(2, "0")}</span>
      </div>

      <div className="flex items-center gap-2.5 px-3 py-2.5">
        <span className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg ring-1 ring-inset", meta.chip)}>
          <Icon className="size-4" aria-hidden="true" />
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="truncate text-[13px] font-medium leading-tight text-foreground">{label}</span>
          <span className="truncate font-mono text-[10px] leading-tight text-subtle">{sub ?? meta.label.toLowerCase()}</span>
        </div>
      </div>

      {(vis || run?.activeTool || (run && run.toolCalls > 0)) && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-border/80 px-3 py-1.5">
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
          {run && run.retries > 0 && state !== "retrying" && (
            <span className="inline-flex items-center gap-0.5 font-mono text-[10px] text-warning" title={`${run.retries} retries`}><RotateCcw className="size-2.5" />{run.retries}</span>
          )}
          {run?.fallback && (
            <span className="inline-flex animate-fade-in items-center gap-1 rounded-md bg-warning/12 px-1 font-mono text-[10px] text-warning" title={`fell back to ${run.fallback}`}>
              <ArrowRightLeft className="size-2.5" />{run.fallback}
            </span>
          )}
          {run?.routed && run.model && !run.fallback && (
            <span className="kind-router inline-flex animate-fade-in items-center gap-1 rounded-md bg-kind/12 px-1 font-mono text-[10px] text-kind" title={`routing policy chose ${run.model}`}>
              <Split className="size-2.5" />{run.model}
            </span>
          )}
          {run && run.toolCalls > 0 && (
            <span className={cn("kind-tool ml-auto inline-flex items-center gap-1 rounded-md px-1 font-mono text-[10px]", run.activeTool ? "bg-kind/15 text-kind" : "text-subtle")}
                  title={run.activeTool ? `calling ${run.activeTool}` : `${run.toolCalls} tool calls`}>
              <Wrench className={cn("size-2.5", run.activeTool && "animate-spin-slow")} />
              {run.activeTool ?? run.toolCalls}
            </span>
          )}
          {run?.latencyMs != null && !run.activeTool && !(run.toolCalls > 0) && (
            <span className="ml-auto font-mono text-[10px] tabular-nums text-subtle">{ms(run.latencyMs)}</span>
          )}
        </div>
      )}

      {showSource && branches.length === 0 && <Handle type="source" position={Position.Right} className={handle} />}
      {branches.length > 0 && (
        // One output handle per branch; edges remember which branch they leave from.
        <div className="flex flex-col items-end gap-1 border-t border-border/80 px-3 py-2">
          {branches.map((b) => (
            <div key={b.id} className="relative flex items-center gap-1.5 pr-1 font-mono text-[10px] text-muted-foreground">
              {data.config.default === b.id && <span className="text-subtle">default</span>}
              <span className="rounded bg-kind/10 px-1.5 py-px text-kind">{b.label || b.id}</span>
              <Handle id={b.id} type="source" position={Position.Right} className={cn(handle, "!-right-[18px]")} />
            </div>
          ))}
        </div>
      )}

      {/* a sweep along the top edge while the step is executing */}
      {state === "running" && (
        <span aria-hidden="true" className="pointer-events-none absolute inset-x-3 -top-px h-px overflow-hidden rounded-full">
          <span className="absolute inset-y-0 w-1/2 animate-sweep bg-gradient-to-r from-transparent via-kind to-transparent" />
        </span>
      )}
    </div>
  );
});
