import { Handle, Position, type NodeProps } from "@xyflow/react";

import { cn } from "@/lib/utils";
import type { WorkflowNodeType } from "@/types";

import { NODE_META } from "./nodeMeta";
import type { BuilderNode } from "./graph";

export function CustomNode({ type, data, selected }: NodeProps<BuilderNode>) {
  const nodeType = type as WorkflowNodeType;
  const meta = NODE_META[nodeType];
  const Icon = meta.icon;
  const label = data.config.label || meta.label;

  const showTarget = nodeType !== "input";
  const showSource = nodeType !== "output";
  const branches = nodeType === "router" ? (data.config.branches ?? []) : [];

  return (
    <div
      className={cn(
        "min-w-[160px] rounded-md border border-l-4 bg-card px-3 py-2 shadow-sm",
        meta.accent,
        selected ? "ring-2 ring-ring" : "border-border",
      )}
    >
      {showTarget && (
        <Handle type="target" position={Position.Left} className="!h-2 !w-2 !bg-muted-foreground" />
      )}

      <div className="flex items-center gap-2">
        <Icon className={cn("h-4 w-4", meta.accent.split(" ").pop())} />
        <div className="flex flex-col">
          <span className="text-sm font-medium leading-tight text-card-foreground">
            {label}
          </span>
          <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
            {meta.label}
          </span>
        </div>
        {data.runStatus && (
          <span
            data-testid="node-status"
            data-status={data.runStatus}
            className={cn(
              "ml-auto rounded-full px-1.5 py-0.5 text-[9px] font-semibold uppercase",
              data.runStatus === "running" && "animate-pulse bg-primary/20 text-primary",
              data.runStatus === "completed" && "bg-success/20 text-success",
              data.runStatus === "reused" && "bg-success/10 text-success",
              data.runStatus === "failed" && "bg-destructive/20 text-destructive",
              data.runStatus === "needs_reconciliation" && "bg-amber-500/20 text-amber-500",
              (data.runStatus === "waiting" ||
                data.runStatus === "skipped" ||
                data.runStatus === "cancelled" ||
                data.runStatus === "not_run") &&
                "bg-secondary text-muted-foreground",
            )}
          >
            {String(data.runStatus).replace("_", " ")}
          </span>
        )}
      </div>

      {showSource && branches.length === 0 && (
        <Handle type="source" position={Position.Right} className="!h-2 !w-2 !bg-muted-foreground" />
      )}
      {branches.length > 0 && (
        // One output handle per branch; edges remember which branch they leave from.
        <div className="mt-2 flex flex-col items-end gap-1 border-t border-border pt-1">
          {branches.map((b) => (
            <div key={b.id} className="relative pr-2 text-[10px] text-muted-foreground">
              {b.label || b.id}
              {data.config.default === b.id && " (default)"}
              <Handle
                id={b.id}
                type="source"
                position={Position.Right}
                className="!-right-[14px] !h-2 !w-2 !bg-amber-500"
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
