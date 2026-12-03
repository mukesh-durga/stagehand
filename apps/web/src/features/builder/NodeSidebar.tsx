import { GripVertical } from "lucide-react";
import { Fragment, type DragEvent } from "react";

import { Kbd } from "@/components/ui/kbd";
import { cn } from "@/lib/utils";
import type { WorkflowNodeType } from "@/types";

import { FlowRail } from "@/features/media/modality";

import { stepEmits, stepReads } from "./mediaGraph";
import { NODE_META, NODE_TYPES_ORDER } from "./nodeMeta";

/** MIME type carried by palette drags; the canvas drop handler reads it. */
export const NODE_DRAG_MIME = "application/x-stagehand-node";

interface NodeSidebarProps {
  onAddNode: (type: WorkflowNodeType) => void;
}

/** Node palette: click to add at a free spot, or drag onto the canvas. */
export function NodeSidebar({ onAddNode }: NodeSidebarProps) {
  const onDragStart = (e: DragEvent, type: WorkflowNodeType) => {
    e.dataTransfer.setData(NODE_DRAG_MIME, type);
    e.dataTransfer.effectAllowed = "move";
  };

  return (
    <aside aria-label="Node palette" className="panel flex shrink-0 gap-1 overflow-x-auto p-2 lg:w-56 lg:flex-col lg:overflow-y-auto lg:overflow-x-visible">
      <span className="index-label hidden px-2 pb-1 pt-1.5 lg:inline-flex"><b>Nodes</b><span aria-hidden="true">/</span>{NODE_TYPES_ORDER.length}</span>
      {NODE_TYPES_ORDER.map((type, i) => {
        const meta = NODE_META[type];
        const Icon = meta.icon;
        const firstMedia = meta.group === "media" && NODE_META[NODE_TYPES_ORDER[i - 1]]?.group !== "media";
        const emits = stepEmits(type, meta.defaultConfig());
        return (
          <Fragment key={type}>
          {firstMedia && (
            <span className="index-label hidden px-2 pb-1 pt-3 lg:inline-flex"><b>Media</b><span aria-hidden="true">/</span>reads files</span>
          )}
          <button
            type="button"
            draggable
            aria-label={meta.label}
            title={meta.description}
            onDragStart={(e) => onDragStart(e, type)}
            onClick={() => onAddNode(type)}
            className={cn(
              meta.kind,
              "group flex shrink-0 items-center gap-2 rounded-lg border border-transparent px-2 py-1.5 text-left lg:gap-2.5",
              emits ? "lg:items-center" : "lg:items-start lg:py-2",
              "transition-[background-color,border-color,transform] duration-fast hover:border-kind/30 hover:bg-kind/[0.06] active:scale-[0.98]",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-violet/60",
              "cursor-grab active:cursor-grabbing",
            )}
          >
            <span className={cn("mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg ring-1 ring-inset", meta.chip)}>
              <Icon className="size-4" aria-hidden="true" />
            </span>
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                {meta.label}
                <Kbd className="ml-auto opacity-0 transition-opacity group-hover:opacity-100 max-lg:hidden">{i + 1}</Kbd>
              </span>
              {emits ? (
                // Media steps: the transformation is the description.
                <FlowRail reads={stepReads(type)} emits={emits} className="mt-0.5 hidden lg:inline-flex" />
              ) : (
                <span className="hidden text-xs leading-snug text-subtle lg:block">{meta.description}</span>
              )}
            </span>
            {!emits && <GripVertical className="mt-1 hidden size-3.5 shrink-0 text-subtle opacity-0 transition-opacity group-hover:opacity-100 lg:block" aria-hidden="true" />}
          </button>
          </Fragment>
        );
      })}
      <p className="mt-auto hidden px-2 pb-1 pt-3 text-2xs leading-relaxed text-subtle lg:block">
        Drag onto the canvas, or press <Kbd>1</Kbd>–<Kbd>9</Kbd>. Connect handles to wire nodes.
      </p>
    </aside>
  );
}
