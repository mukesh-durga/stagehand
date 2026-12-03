import { memo, useMemo } from "react";

import { cn } from "@/lib/utils";
import type { WorkflowGraph } from "@/types";

const W = 320;
const H = 132;
const PAD = 18;
const NODE_W = 30;
const NODE_H = 14;

/**
 * A workflow's real graph, drawn small: each node at its saved position in
 * its kind colour, edges as curves. A picture of what the workflow is, for
 * lists and templates. Decorative: the list row carries the name and counts.
 */
export const WorkflowThumb = memo(function WorkflowThumb({ graph, className }: { graph: WorkflowGraph; className?: string }) {
  const layout = useMemo(() => {
    const nodes = graph.nodes;
    if (nodes.length === 0) return null;
    const xs = nodes.map((n) => n.position.x), ys = nodes.map((n) => n.position.y);
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    const sx = (W - 2 * PAD - NODE_W) / Math.max(1, maxX - minX);
    const sy = (H - 2 * PAD - NODE_H) / Math.max(1, maxY - minY);
    const at = new Map(nodes.map((n) => [n.id, {
      x: maxX === minX ? (W - NODE_W) / 2 : PAD + (n.position.x - minX) * sx,
      y: maxY === minY ? (H - NODE_H) / 2 : PAD + (n.position.y - minY) * sy,
      type: n.type,
    }]));
    return { at, edges: graph.edges.filter((e) => at.has(e.source) && at.has(e.target)) };
  }, [graph]);

  return (
    <div className={cn("canvas-surface relative overflow-hidden", className)} aria-hidden="true">
      <div className="absolute inset-0 bg-dots opacity-60" />
      {layout && (
        <svg viewBox={`0 0 ${W} ${H}`} className="relative size-full" preserveAspectRatio="xMidYMid meet">
          {layout.edges.map((e) => {
            const s = layout.at.get(e.source)!, t = layout.at.get(e.target)!;
            const x1 = s.x + NODE_W, y1 = s.y + NODE_H / 2, x2 = t.x, y2 = t.y + NODE_H / 2, mx = (x1 + x2) / 2;
            return <path key={e.id} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} fill="none" strokeWidth="1.2" className={cn(`kind-${s.type}`, "stroke-kind/45")} />;
          })}
          {[...layout.at.entries()].map(([id, n]) => (
            <g key={id} className={`kind-${n.type}`}>
              <rect x={n.x} y={n.y} width={NODE_W} height={NODE_H} rx="4" className="fill-surface-raised stroke-kind/70" strokeWidth="1" />
              <rect x={n.x + 3.5} y={n.y + 3.5} width="7" height="7" rx="2" className="fill-kind" />
              <rect x={n.x + 13} y={n.y + 5.5} width="12" height="3" rx="1.5" className="fill-kind/35" />
            </g>
          ))}
        </svg>
      )}
    </div>
  );
});

const KIND_NAMES: [string, string, string][] = [
  ["agent", "agent", "agents"], ["tool", "tool", "tools"], ["router", "router", "routers"],
  ["vision", "vision step", "vision steps"], ["document", "document step", "document steps"],
  ["transcribe", "transcription", "transcriptions"], ["retrieve", "retrieval", "retrievals"],
];

/** "2 agents · 3 tools · 1 router" from the graph (inputs and outputs are implied). */
export function describeGraph(graph: WorkflowGraph): string {
  const parts = KIND_NAMES.map(([type, one, many]) => {
    const n = graph.nodes.filter((x) => x.type === type).length;
    return n ? `${n} ${n === 1 ? one : many}` : null;
  }).filter(Boolean);
  return parts.length ? parts.join(" · ") : `${graph.nodes.length} nodes`;
}
