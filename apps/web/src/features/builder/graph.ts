import type { Edge, Node } from "@xyflow/react";

import type {
  NodeRunStatus,
  WorkflowEdge,
  WorkflowGraph,
  WorkflowNodeConfig,
  WorkflowNodeType,
} from "@/types";

/** Data carried on a React Flow node in the builder. */
export interface BuilderNodeData extends Record<string, unknown> {
  config: WorkflowNodeConfig;
  /** Live execution status from trace events (UI-only, not persisted). */
  runStatus?: NodeRunStatus;
  /** Compact live details for the canvas (Phase 32; UI-only). */
  run?: NodeRunBadge;
}

/** What the canvas shows besides the phase: retries, recovery, tools, model. */
export interface NodeRunBadge {
  retries: number;
  /** node_started count: > 1 means the step was re-executed after an interruption. */
  starts: number;
  toolCalls: number;
  activeTool?: string;
  model?: string;
  latencyMs?: number;
  /** The model the node fell back to, when its first choice failed. */
  fallback?: string;
  /** True when a routing policy (not a pinned model) chose `model`. */
  routed?: boolean;
  /** Media steps: files loaded so far ("kind:name"), from artifact_loaded events. */
  files?: string[];
  /** Media steps: one line from the result event ("1/1 pages · ocr"). */
  mediaNote?: string;
  /** The model or processor the capability filter chose. */
  processor?: string;
  /** True once the step moved to the user's own provider key (resource_switched). */
  ownKey?: boolean;
}

export type BuilderNode = Node<BuilderNodeData>;
export type BuilderEdge = Edge<{ condition?: string }>;

/** Convert React Flow state into the backend WorkflowGraph shape. */
export function toWorkflowGraph(
  nodes: BuilderNode[],
  edges: BuilderEdge[],
): WorkflowGraph {
  return {
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.type as WorkflowNodeType,
      position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      config: n.data.config,
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      condition: e.data?.condition ?? null,
      // Router branch the edge leaves from (null for ordinary edges).
      sourceHandle: e.sourceHandle ?? null,
    })),
  };
}

/** Convert a backend WorkflowGraph into React Flow nodes and edges. */
export function fromWorkflowGraph(graph: WorkflowGraph): {
  nodes: BuilderNode[];
  edges: BuilderEdge[];
} {
  return {
    nodes: graph.nodes.map((n) => ({
      id: n.id,
      type: n.type,
      position: n.position,
      data: { config: n.config },
    })),
    edges: graph.edges.map((e: WorkflowEdge) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: e.sourceHandle ?? undefined,
      label: e.sourceHandle ?? undefined,
      data: { condition: e.condition ?? undefined },
    })),
  };
}
