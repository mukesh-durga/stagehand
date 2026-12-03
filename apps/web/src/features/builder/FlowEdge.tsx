import { BaseEdge, EdgeLabelRenderer, getBezierPath, useInternalNode, type EdgeProps } from "@xyflow/react";
import { memo } from "react";

import { DATA_KIND, KindGlyph } from "@/features/media/modality";
import type { WorkflowNodeConfig, WorkflowNodeType } from "@/types";

import type { BuilderEdge } from "./graph";
import { stepEmits } from "./mediaGraph";

/**
 * The canvas edge. Its colour comes from the kind of node it leaves, and
 * while it carries data into a running node (`animated`, set from real run
 * state by decorateEdges) packets travel along it. The packets are SVG
 * animateMotion: no JavaScript runs per frame, and CSS hides them under
 * prefers-reduced-motion.
 *
 * An edge leaving a media step also marks what it carries (transcript,
 * fields, passages, text or JSON) with that kind's icon; the receiving node
 * names it. Together they show where an image, a PDF or a call turned into
 * something an agent can reason over.
 */
export const FlowEdge = memo(function FlowEdge({
  id, source, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, label, markerEnd, animated,
}: EdgeProps<BuilderEdge>) {
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition });
  const src = useInternalNode(source);
  const kind = src?.type ?? "agent";
  const carries = src ? stepEmits(kind as WorkflowNodeType, (src.data as { config: WorkflowNodeConfig }).config) : null;
  const hasLabel = label != null && label !== "";
  return (
    <g style={{ ["--edge-kind" as string]: `var(--node-${kind})` }}>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} />
      {animated && [0, 1].map((k) => (
        <circle key={k} r={k === 0 ? 3.6 : 2.4} className="edge-packet" opacity="0">
          <animateMotion dur="1.2s" begin={`${-k * 0.6}s`} repeatCount="indefinite" path={path} />
          <animate attributeName="opacity" dur="1.2s" begin={`${-k * 0.6}s`} repeatCount="indefinite" values="0;1;1;0" keyTimes="0;0.15;0.8;1" />
        </circle>
      ))}
      {(hasLabel || carries) && (
        <EdgeLabelRenderer>
          {hasLabel ? (
            <span
              className={`edge-label nodrag nopan kind-${kind}`}
              style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
            >
              {label}
            </span>
          ) : carries ? (
            <span
              data-testid="edge-carries"
              data-active={animated ? "true" : undefined}
              title={`carries ${DATA_KIND[carries].label}: ${DATA_KIND[carries].hint}`}
              className={`edge-label edge-carries nodrag nopan kind-${kind}`}
              style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
            >
              <KindGlyph kind={carries} className="size-2.5" />
              <span className="sr-only">{DATA_KIND[carries].label}</span>
            </span>
          ) : null}
        </EdgeLabelRenderer>
      )}
    </g>
  );
});

export const edgeTypes = { default: FlowEdge };
