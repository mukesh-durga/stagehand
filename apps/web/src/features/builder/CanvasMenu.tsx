import { Copy, Maximize, Trash2 } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { Kbd } from "@/components/ui/kbd";
import { cn } from "@/lib/utils";
import type { WorkflowNodeType } from "@/types";

import { NODE_META, NODE_TYPES_ORDER } from "./nodeMeta";

/** Where the menu was opened: on a node, or on empty canvas at a flow position. */
export interface CanvasMenuTarget {
  /** Pointer position relative to the canvas box, in pixels. */
  x: number;
  y: number;
  nodeId?: string;
  /** Flow coordinates under the pointer (for "add here"). */
  flow?: { x: number; y: number };
}

/**
 * Right-click menu for the canvas. On a node: duplicate or delete it. On empty
 * canvas: add a node at that point, or fit the view. Arrow keys move, Enter
 * activates, Escape or a click elsewhere closes.
 */
export function CanvasMenu({
  target,
  onClose,
  onAdd,
  onDuplicate,
  onDelete,
  onFit,
}: {
  target: CanvasMenuTarget;
  onClose: () => void;
  onAdd: (type: WorkflowNodeType, at: { x: number; y: number }) => void;
  onDuplicate: (nodeId: string) => void;
  onDelete: (nodeId: string) => void;
  onFit: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ left: target.x, top: target.y });
  const mod = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";

  // Keep the menu inside the canvas box.
  useLayoutEffect(() => {
    const el = ref.current;
    const box = el?.offsetParent as HTMLElement | null;
    if (!el || !box) return;
    setPos({
      left: Math.max(8, Math.min(target.x, box.clientWidth - el.offsetWidth - 8)),
      top: Math.max(8, Math.min(target.y, box.clientHeight - el.offsetHeight - 8)),
    });
    el.querySelector<HTMLButtonElement>("[role=menuitem]")?.focus();
  }, [target]);

  useEffect(() => {
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) onClose(); };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [onClose]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const items = [...(ref.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])];
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    if (e.key === "Escape") { e.stopPropagation(); onClose(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
    else if (e.key === "Home") { e.preventDefault(); items[0]?.focus(); }
    else if (e.key === "End") { e.preventDefault(); items[items.length - 1]?.focus(); }
    else if (e.key === "Tab") onClose();
    // Single-key canvas shortcuts must not fire while the menu has focus.
    if (e.key.length === 1) e.stopPropagation();
  };

  const run = (fn: () => void) => () => { fn(); onClose(); };
  const item = "flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-left text-sm text-foreground outline-none transition-colors duration-fast hover:bg-white/[0.06] focus-visible:bg-white/[0.08]";

  return (
    <div
      ref={ref}
      role="menu"
      aria-label={target.nodeId ? `Actions for ${target.nodeId}` : "Canvas actions"}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => e.preventDefault()}
      className="panel-glass absolute z-20 w-52 origin-top-left animate-pop-in p-1"
      style={pos}
    >
      {target.nodeId ? (
        <>
          <button type="button" role="menuitem" className={item} onClick={run(() => onDuplicate(target.nodeId!))}>
            <Copy className="size-4 text-muted-foreground" aria-hidden="true" /> Duplicate
            <span className="ml-auto flex gap-0.5"><Kbd>{mod}</Kbd><Kbd>D</Kbd></span>
          </button>
          <button type="button" role="menuitem" className={cn(item, "text-destructive")} onClick={run(() => onDelete(target.nodeId!))}>
            <Trash2 className="size-4" aria-hidden="true" /> Delete node
          </button>
        </>
      ) : (
        <>
          <span className="block px-2 pb-1 pt-1.5 font-mono text-2xs uppercase tracking-[0.14em] text-subtle">Add here</span>
          {NODE_TYPES_ORDER.map((type, i) => {
            const meta = NODE_META[type];
            return (
              <button key={type} type="button" role="menuitem" className={item}
                      onClick={run(() => onAdd(type, target.flow ?? { x: 80, y: 80 }))}>
                <span className={cn("flex size-5 items-center justify-center rounded ring-1 ring-inset", meta.chip)}>
                  <meta.icon className="size-3" aria-hidden="true" />
                </span>
                {meta.label}
                <Kbd className="ml-auto">{i + 1}</Kbd>
              </button>
            );
          })}
          <div className="my-1 h-px bg-border" role="separator" />
          <button type="button" role="menuitem" className={item} onClick={run(onFit)}>
            <Maximize className="size-4 text-muted-foreground" aria-hidden="true" /> Fit view
            <Kbd className="ml-auto">F</Kbd>
          </button>
        </>
      )}
    </div>
  );
}
