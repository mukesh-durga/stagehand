import type { NodeStates } from "@/lib/runTrace";
import type { NodeRunStatus } from "@/types";

import type { NodeRunState } from "@/lib/runTrace";

import type { BuilderEdge, BuilderNode, NodeRunBadge } from "./graph";

function badgeOf(s: NodeRunState): NodeRunBadge {
  const active = [...s.toolCalls].reverse().find((c) => c.status === "running");
  return {
    retries: s.retries, starts: s.starts, toolCalls: s.toolCalls.length, activeTool: active?.tool,
    model: s.models[s.models.length - 1] ?? s.routing?.selected, latencyMs: s.latencyMs,
    fallback: s.fallbackModel, routed: Boolean(s.routing),
    files: s.media?.files.map((f) => `${f.kind}:${f.name}`), mediaNote: s.media?.note,
    processor: s.media?.processor, ownKey: s.media?.switchedTo === "byok" || undefined,
  };
}

const sameBadge = (a: NodeRunBadge | undefined, b: NodeRunBadge) =>
  !!a && a.retries === b.retries && a.starts === b.starts && a.toolCalls === b.toolCalls &&
  a.activeTool === b.activeTool && a.model === b.model && a.latencyMs === b.latencyMs &&
  a.fallback === b.fallback && a.routed === b.routed && a.mediaNote === b.mediaNote &&
  a.processor === b.processor && a.ownKey === b.ownKey && (a.files?.join("|") ?? "") === (b.files?.join("|") ?? "");

/**
 * Apply per-node run state to the canvas. Only nodes whose state object
 * changed are replaced; if none changed, the same array is returned (no
 * re-render). With per-frame batching this is one canvas update per frame,
 * however many events arrived.
 */
export function applyNodeStates(nodes: BuilderNode[], prev: NodeStates, next: NodeStates): BuilderNode[] {
  let changed = false;
  const out = nodes.map((n) => {
    const s = next[n.id];
    if (!s || s === prev[n.id]) return n;
    const run = badgeOf(s);
    if (n.data.runStatus === s.phase && sameBadge(n.data.run, run)) return n;
    changed = true;
    return { ...n, data: { ...n.data, runStatus: s.phase as NodeRunStatus, run } };
  });
  return changed ? out : nodes;
}

/** Edge classes during a run (styled in index.css). */
export type EdgeRunClass = "run-taken" | "run-not-taken" | "run-active" | undefined;

function edgeClass(e: BuilderEdge, states: NodeStates): EdgeRunClass {
  const source = states[e.source];
  const target = states[e.target];
  if (source?.branch && e.sourceHandle) {
    return source.branch.selected.includes(e.sourceHandle) ? "run-taken" : "run-not-taken";
  }
  if (target?.phase === "skipped") return "run-not-taken";
  if (target?.phase === "running") return "run-active";
  return undefined;
}

/**
 * Show conditional routing on the canvas: the branch a router took is
 * highlighted, branches it did not take (and edges into skipped nodes) are
 * dimmed and dashed, and edges into running nodes are animated.
 */
export function decorateEdges(edges: BuilderEdge[], states: NodeStates): BuilderEdge[] {
  let changed = false;
  const out = edges.map((e) => {
    const cls = edgeClass(e, states);
    const animated = cls === "run-active";
    if ((e.className || undefined) === cls && Boolean(e.animated) === animated) return e;
    changed = true;
    return { ...e, className: cls, animated };
  });
  return changed ? out : edges;
}
