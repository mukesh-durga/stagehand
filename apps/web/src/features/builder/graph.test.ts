import { describe, expect, it } from "vitest";

import { fromWorkflowGraph, toWorkflowGraph, type BuilderEdge, type BuilderNode } from "./graph";
import { validateWorkflow } from "./validation";

const nodes: BuilderNode[] = [
  { id: "in", type: "input", position: { x: 0.4, y: 0 }, data: { config: { label: "In" } } },
  {
    id: "route",
    type: "router",
    position: { x: 200.6, y: 10 },
    data: {
      config: {
        label: "Route",
        branches: [{ id: "billing", condition: { field: "json.queue", op: "eq", value: "billing" } }],
        default: "billing",
      },
    },
  },
  { id: "out", type: "output", position: { x: 400, y: 0 }, data: { config: { label: "Out" } } },
];
const edges: BuilderEdge[] = [
  { id: "e1", source: "in", target: "route" },
  { id: "e2", source: "route", target: "out", sourceHandle: "billing" },
];

describe("graph conversion", () => {
  it("persists router branch handles and rounds positions", () => {
    const g = toWorkflowGraph(nodes, edges);
    expect(g.edges[1].sourceHandle).toBe("billing");
    expect(g.edges[0].sourceHandle).toBeNull();
    expect(g.nodes[1].position).toEqual({ x: 201, y: 10 });
  });

  it("round-trips through the backend shape", () => {
    const back = fromWorkflowGraph(toWorkflowGraph(nodes, edges));
    expect(back.edges[1].sourceHandle).toBe("billing");
    expect(back.edges[0].sourceHandle).toBeUndefined();
    expect(back.nodes[1].data.config.branches?.[0].id).toBe("billing");
  });
});

describe("client-side validation", () => {
  it("accepts a well-formed graph", () => {
    expect(validateWorkflow("wf", toWorkflowGraph(nodes, edges))).toEqual([]);
  });

  it("reports missing name, output node and dangling edges", () => {
    const errors = validateWorkflow("", {
      nodes: [{ id: "in", type: "input", position: { x: 0, y: 0 }, config: { label: "" } }],
      edges: [{ id: "e", source: "in", target: "ghost" }],
    });
    expect(errors.join(" ")).toMatch(/name is required/);
    expect(errors.join(" ")).toMatch(/output node/);
    expect(errors.length).toBeGreaterThanOrEqual(3);
  });
});
