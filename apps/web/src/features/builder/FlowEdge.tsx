import { BaseEdge, EdgeLabelRenderer, getBezierPath, useInternalNode, type EdgeProps } from "@xyflow/react";
import { memo } from "react";

import type { BuilderEdge } from "./graph";

/**
 * The canvas edge. Its colour comes from the kind of node it leaves, and
 * while it carries data into a running node (`animated`, set from real run
 * state by decorateEdges) packets travel along it. The packets are SVG
 * animateMotion: no JavaScript runs per frame, and CSS hides them under
 * prefers-reduced-motion.
 */
export const FlowEdge = memo(function FlowEdge({
  id, source, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, label, markerEnd, animated,
}: EdgeProps<BuilderEdge>) {
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition });
  const kind = useInternalNode(source)?.type ?? "agent";
  return (
    <g style={{ ["--edge-kind" as string]: `var(--node-${kind})` }}>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} />
      {animated && [0, 1].map((k) => (
        <circle key={k} r={k === 0 ? 3.6 : 2.4} className="edge-packet" opacity="0">
          <animateMotion dur="1.2s" begin={`${-k * 0.6}s`} repeatCount="indefinite" path={path} />
          <animate attributeName="opacity" dur="1.2s" begin={`${-k * 0.6}s`} repeatCount="indefinite" values="0;1;1;0" keyTimes="0;0.15;0.8;1" />
        </circle>
      ))}
      {label != null && label !== "" && (
        <EdgeLabelRenderer>
          <span
            className={`edge-label nodrag nopan kind-${kind}`}
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
          >
            {label}
          </span>
        </EdgeLabelRenderer>
      )}
    </g>
  );
});

export const edgeTypes = { default: FlowEdge };
