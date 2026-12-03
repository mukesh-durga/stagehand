import { describe, expect, it } from "vitest";

import { reduceNodeStates } from "@/lib/runTrace";
import type { TraceEvent } from "@/types";

import type { BuilderEdge, BuilderNode } from "./graph";
import { applyNodeStates, decorateEdges } from "./liveRun";

let n = 0;
const ev = (type: string, node_id: string, metadata: Record<string, unknown> = {}): TraceEvent => ({
  event_id: `e${++n}`, run_id: "r", workflow_id: "w", workflow_version_id: "v", node_id, event_type: type,
  status: "", timestamp: new Date(1_700_000_000_000 + n).toISOString(), latency_ms: 0, model_name: "",
  input_tokens: 0, output_tokens: 0, estimated_cost_usd: 0, tool_name: "", retry_count: 0, error_message: "",
  metadata_json: { seq: n, ...metadata },
});
const node = (id: string): BuilderNode => ({ id, type: "agent", position: { x: 0, y: 0 }, data: { config: {} } } as BuilderNode);
const edge = (id: string, source: string, target: string, sourceHandle?: string): BuilderEdge =>
  ({ id, source, target, sourceHandle, data: {} }) as BuilderEdge;

describe("applyNodeStates", () => {
  it("replaces only nodes whose state changed and keeps the array when nothing did", () => {
    const nodes = ["a", "b", "c"].map(node);
    const s1 = reduceNodeStates({}, [ev("node_started", "a"), ev("node_started", "b")]);
    const after1 = applyNodeStates(nodes, {}, s1);
    expect(after1.map((x) => x.data.runStatus)).toEqual(["running", "running", undefined]);
    expect(after1[2]).toBe(nodes[2]);
    const s2 = reduceNodeStates(s1, [ev("node_completed", "a")]);
    const after2 = applyNodeStates(after1, s1, s2);
    expect(after2[0].data.runStatus).toBe("completed");
    expect(after2[1]).toBe(after1[1]); // b untouched
    expect(applyNodeStates(after2, s2, s2)).toBe(after2);
  });

  it("applies a burst of events as one update", () => {
    const nodes = Array.from({ length: 300 }, (_, i) => node(`n${i}`));
    const burst = nodes.flatMap((x) => [ev("node_started", x.id), ev("node_completed", x.id)]);
    const states = reduceNodeStates({}, burst); // one frame's worth
    const out = applyNodeStates(nodes, {}, states);
    expect(out.every((x) => x.data.runStatus === "completed")).toBe(true);
  });
});

describe("decorateEdges", () => {
  it("highlights the taken branch, dims the rest and edges into skipped nodes", () => {
    const edges = [
      edge("e1", "router", "yes_path", "yes"),
      edge("e2", "router", "no_path", "no"),
      edge("e3", "no_path", "after_no"),
      edge("e4", "yes_path", "out"),
    ];
    const states = reduceNodeStates({}, [
      ev("branch_selected", "router", { selected: ["yes"], evaluations: { yes: true, no: false }, default_used: false }),
      ev("node_skipped", "no_path", { reason: "not on a selected branch" }),
      ev("node_skipped", "after_no", { reason: "not on a selected branch" }),
      ev("node_started", "out"),
    ]);
    const out = decorateEdges(edges, states);
    expect(out.map((e) => e.className)).toEqual(["run-taken", "run-not-taken", "run-not-taken", "run-active"]);
    expect(out[3].animated).toBe(true);
    expect(decorateEdges(out, states)).toBe(out); // stable: no re-render
    expect(decorateEdges(out, {}).map((e) => e.className)).toEqual([undefined, undefined, undefined, undefined]);
  });
});

describe("media badges on the canvas", () => {
  it("carries loaded files and the result line to the node, and updates when they change", () => {
    const nodes = [node("doc")];
    const s1 = reduceNodeStates({}, [ev("node_started", "doc"), ev("artifact_loaded", "doc", { artifact_id: "a1", filename: "inv.pdf", kind: "document" })]);
    const after1 = applyNodeStates(nodes, {}, s1);
    expect(after1[0].data.run?.files).toEqual(["pdf:inv.pdf"]);
    const s2 = reduceNodeStates(s1, [ev("document_processed", "doc", { pages_read: 2, page_count: 3, methods: { native: 2 } })]);
    const after2 = applyNodeStates(after1, s1, s2);
    expect(after2[0]).not.toBe(after1[0]);
    expect(after2[0].data.run?.mediaNote).toBe("2/3 pages · native");
    const s3 = reduceNodeStates(s2, [ev("resource_switched", "doc", { selected_resource: "byok" })]);
    expect(applyNodeStates(after2, s2, s3)[0].data.run?.ownKey).toBe(true);
  });
});
