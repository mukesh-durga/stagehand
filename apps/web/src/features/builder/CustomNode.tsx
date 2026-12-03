import { Handle, Position, useStore, useUpdateNodeInternals, type NodeProps } from "@xyflow/react";
import { ArrowRightLeft, Check, KeyRound, Paperclip, RotateCcw, Split, Wrench } from "lucide-react";
import { memo, useEffect } from "react";

import { STATE_TONES, StatusDot, type ExecState } from "@/components/ui/status";
import { acceptKind, FlowRail, KindChip, KindGlyph, type DataKind } from "@/features/media/modality";
import { cn } from "@/lib/utils";
import type { WorkflowNodeConfig, WorkflowNodeType } from "@/types";

import type { BuilderNode } from "./graph";
import { artifactNames, artifactSlots, incomingKinds, stepEmits, stepReads } from "./mediaGraph";
import { MEDIA_NODE_TYPES, NODE_META } from "./nodeMeta";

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

function summary(type: WorkflowNodeType, c: WorkflowNodeConfig): string | null {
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
  // Media steps: the engine or model that will read the file.
  if (type === "vision") return typeof c.model === "string" && c.model ? c.model : "vision model · auto";
  if (type === "document") {
    const n = (c.fields ?? []).length;
    return `${String(c.mode ?? "auto")} · ${n} field${n === 1 ? "" : "s"}`;
  }
  if (type === "transcribe") return `whisper.cpp · ${String(c.language ?? "auto")}`;
  if (type === "retrieve") return `top ${String(c.topK ?? 4)} · ${c.scope === "library" ? "library" : "this run"}`;
  return null;
}

const ms = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}s` : `${v}ms`);

/**
 * The icon chip. While a media step is executing, a reading line passes down
 * it (vision, document, retrieve) or level bars move (transcribe): the motion
 * exists only between that node's node_started and its end event.
 */
function IconChip({ type, busy }: { type: WorkflowNodeType; busy: boolean }) {
  const meta = NODE_META[type];
  const Icon = meta.icon;
  const media = MEDIA_NODE_TYPES.has(type);
  return (
    <span className={cn("relative flex size-8 shrink-0 items-center justify-center overflow-hidden rounded-lg ring-1 ring-inset", meta.chip)}>
      {busy && type === "transcribe" ? (
        <span className="flex h-4 items-center gap-[2px]" aria-hidden="true">
          {[0, 1, 2, 3].map((k) => (
            <span key={k} className="h-full w-[2.5px] origin-center rounded-full bg-kind motion-safe:animate-eq" style={{ animationDelay: `${k * -0.22}s` }} />
          ))}
        </span>
      ) : (
        <Icon className="size-4" aria-hidden="true" />
      )}
      {busy && media && type !== "transcribe" && (
        <span aria-hidden="true" className="absolute inset-x-1 top-[3px] h-px rounded-full bg-kind shadow-[0_0_6px_hsl(var(--kind))] motion-safe:animate-scan" />
      )}
    </span>
  );
}

/**
 * A canvas node: a typed header (kind and position in the graph), the node's
 * name and what it will do, what it reads and produces (media steps), and
 * during a run a status row driven by real trace events: phase, retries, the
 * model a policy chose, a fallback model, the tool being called right now,
 * and for media steps the files loaded and the result of processing them.
 */
export const CustomNode = memo(function CustomNode({ id, type, data, selected }: NodeProps<BuilderNode>) {
  const nodeType = type as WorkflowNodeType;
  const meta = NODE_META[nodeType];
  const config = data.config;
  const label = (config.label as string) || meta.label;
  const showTarget = nodeType !== "input";
  const showSource = nodeType !== "output";
  const isMedia = MEDIA_NODE_TYPES.has(nodeType);
  const branches = nodeType === "router" ? (data.config.branches ?? []) : [];
  // Position in the graph, shown as "02" in the header. A number selector: the
  // node re-renders only when its own index changes.
  const index = useStore((s) => s.nodes.findIndex((n) => n.id === id));
  // What flows in. Selectors return strings so a node re-renders only when its
  // own answer changes, not on every canvas update.
  // Input: the files the graph's media steps will ask for ("invoice:pdf+image|call:audio").
  const slotKey = useStore((s) =>
    nodeType !== "input" ? "" : artifactSlots((s.nodes as BuilderNode[]).map((n) => ({ id: n.id, type: n.type as WorkflowNodeType, config: n.data.config })))
      .map((slot) => `${slot.name}:${slot.accepts.join("+")}`).join("|"));
  // Other steps: the data kinds arriving from media steps directly upstream.
  const joinKey = useStore((s) =>
    nodeType === "input" || isMedia ? "" : incomingKinds(id, s.nodes as BuilderNode[], s.edges).join(","));
  const slots = slotKey ? slotKey.split("|").map((x) => { const [name, acc] = x.split(":"); return { name, accepts: acc ? acc.split("+") : [] }; }) : [];
  const joins = joinKey ? (joinKey.split(",") as DataKind[]) : [];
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
  const busy = state === "running" || state === "retrying";
  const handle = "!size-[11px] !border-2 !border-surface-raised !bg-kind";
  const emits = stepEmits(nodeType, config);
  const names = isMedia ? artifactNames(config) : [];
  const files = isMedia ? (run?.files ?? []) : [];
  const showMediaRun = isMedia && run && (files.length > 0 || run.mediaNote || run.ownKey);
  const showRun = run && (run.retries > 0 || run.fallback || (run.routed && run.model) || run.toolCalls > 0);

  return (
    <div
      data-state={state}
      className={cn(
        meta.kind,
        // Seeded templates place columns 220 px apart: a card never grows past 208 px, so neighbours cannot touch.
        "group relative min-w-[192px] max-w-[208px] rounded-[13px] border bg-surface-raised/95 shadow-e2 backdrop-blur",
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

      {/* typed header: kind, live status, then latency (after a run) or the node's index */}
      <div className="flex h-[22px] items-center gap-1.5 rounded-t-xl border-b border-kind/20 bg-kind/[0.11] px-3">
        <span className="font-mono text-[9.5px] font-medium uppercase tracking-[0.14em] text-kind">{meta.label}</span>
        {vis && tone && (
          <span
            data-testid="node-status"
            data-status={data.runStatus}
            className={cn("inline-flex animate-fade-in items-center gap-1 font-mono text-[9.5px] font-medium uppercase tracking-wide", tone.text)}
          >
            {state === "completed" ? <Check className="size-3 animate-pop-in" strokeWidth={3.5} aria-hidden="true" /> : <StatusDot state={vis.state} className="size-1.5" />}
            {vis.label}
          </span>
        )}
        <span className="ml-auto font-mono text-[9.5px] tabular-nums text-kind/70">
          {run?.latencyMs != null && state !== "running" ? ms(run.latencyMs) : String(index + 1).padStart(2, "0")}
        </span>
      </div>

      <div className="flex items-center gap-2.5 px-3 py-2">
        <IconChip type={nodeType} busy={busy} />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="truncate text-[13px] font-medium leading-tight text-foreground" title={label}>{label}</span>
          <span className="truncate font-mono text-[10px] leading-tight text-subtle">{sub ?? meta.label.toLowerCase()}</span>
        </div>
      </div>

      {/* Media steps: what is read, and what the next step receives. */}
      {isMedia && emits && (
        <div data-testid="node-io" className="flex items-center justify-between gap-2 border-t border-border/80 px-3 py-1">
          <FlowRail reads={stepReads(nodeType)} emits={emits} />
          {names.length > 0 && (
            <span className="min-w-0 truncate font-mono text-[10px] text-subtle" title={`reads input.artifacts.${names.join(", ")}`}>
              {names.join(", ")}
            </span>
          )}
        </div>
      )}

      {/* The input: files a run must attach for the media steps in this graph. */}
      {slots.length > 0 && (
        <div data-testid="node-files" className="flex flex-col gap-1 border-t border-border/80 px-3 py-1.5">
          <span className="flex items-center gap-1 font-mono text-[9.5px] uppercase tracking-[0.12em] text-subtle">
            <Paperclip className="size-2.5" aria-hidden="true" /> files for a run
          </span>
          {slots.map((s) => (
            <span key={s.name} className="flex items-center justify-between gap-2 font-mono text-[10px]">
              <span className="truncate text-foreground">{s.name}</span>
              <span className="flex shrink-0 items-center gap-1 text-kind" role="img"
                    aria-label={s.accepts.length ? `accepts ${s.accepts.join(", ")}` : "no file kind fits every step"}
                    title={s.accepts.length ? `accepts ${s.accepts.join(", ")}` : "the steps reading this name accept no common file kind"}>
                {s.accepts.length ? s.accepts.map((k) => <KindGlyph key={k} kind={acceptKind(k)} className="size-3" />) : <span className="text-warning">conflict</span>}
              </span>
            </span>
          ))}
        </div>
      )}

      {/* Different kinds of extracted data meet here. */}
      {joins.length > 0 && (
        <div data-testid="node-joins" className="kind-media flex flex-wrap items-center gap-1 border-t border-border/80 px-3 py-1">
          <span className="font-mono text-[9.5px] uppercase tracking-[0.12em] text-subtle">{joins.length > 1 ? "joins" : "from"}</span>
          {joins.map((k) => <KindChip key={k} kind={k} tone="kind" />)}
        </div>
      )}

      {/* Media activity, from artifact_loaded and the step's result event. */}
      {showMediaRun && (
        <div data-testid="node-media-run" className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-border/80 px-3 py-1">
          {files.slice(0, 2).map((f) => {
            const [kind, ...rest] = f.split(":");
            return <KindChip key={f} kind={acceptKind(kind)} tone="kind" className="max-w-[130px] animate-pop-in"><span className="truncate">{rest.join(":")}</span></KindChip>;
          })}
          {files.length > 2 && <span className="font-mono text-[10px] text-subtle">+{files.length - 2}</span>}
          {run.mediaNote && <span className="animate-fade-in font-mono text-[10px] text-muted-foreground">{run.mediaNote}</span>}
          {run.ownKey && (
            <span className="inline-flex animate-fade-in items-center gap-1 rounded-md bg-warning/12 px-1 font-mono text-[10px] text-warning" title="This step moved to your own provider key (resource_switched)">
              <KeyRound className="size-2.5" aria-hidden="true" />your key
            </span>
          )}
        </div>
      )}

      {showRun && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-border/80 px-3 py-1">
          {run.retries > 0 && (
            <span className="inline-flex items-center gap-0.5 font-mono text-[10px] text-warning" title={`${run.retries} retries`}><RotateCcw className={cn("size-2.5", state === "retrying" && "animate-spin-slow")} />{run.retries}</span>
          )}
          {run.fallback && (
            <span className="inline-flex animate-fade-in items-center gap-1 rounded-md bg-warning/12 px-1 font-mono text-[10px] text-warning" title={`fell back to ${run.fallback}`}>
              <ArrowRightLeft className="size-2.5" />{run.fallback}
            </span>
          )}
          {run.routed && run.model && !run.fallback && (
            <span className="kind-router inline-flex animate-fade-in items-center gap-1 rounded-md bg-kind/12 px-1 font-mono text-[10px] text-kind" title={`routing policy chose ${run.model}`}>
              <Split className="size-2.5" />{run.model}
            </span>
          )}
          {run.toolCalls > 0 && (
            <span className={cn("kind-tool ml-auto inline-flex items-center gap-1 rounded-md px-1 font-mono text-[10px]", run.activeTool ? "bg-kind/15 text-kind" : "text-subtle")}
                  title={run.activeTool ? `calling ${run.activeTool}` : `${run.toolCalls} tool calls`}>
              <Wrench className={cn("size-2.5", run.activeTool && "animate-spin-slow")} />
              {run.activeTool ?? run.toolCalls}
            </span>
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
