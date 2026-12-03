import { describe, expect, it } from "vitest";

import { reduceNodeStates } from "@/lib/runTrace";
import type { TraceEvent } from "@/types";

import { runFiles } from "./RunFiles";

let n = 0;
const ev = (type: string, node_id: string, metadata: Record<string, unknown> = {}): TraceEvent => ({
  event_id: `e${++n}`, run_id: "r", workflow_id: "w", workflow_version_id: "v", node_id, event_type: type,
  status: "", timestamp: new Date(1_700_000_000_000 + n).toISOString(), latency_ms: 0, model_name: "",
  input_tokens: 0, output_tokens: 0, estimated_cost_usd: 0, tool_name: "", retry_count: 0, error_message: "",
  metadata_json: { seq: n, ...metadata },
});

describe("runFiles", () => {
  it("joins the names in the run input with the steps that loaded each file", () => {
    const states = reduceNodeStates({}, [
      ev("artifact_loaded", "doc", { artifact_id: "A", filename: "contract.pdf", kind: "document" }),
      ev("document_processed", "doc", { pages_read: 1, page_count: 1, methods: { native: 1 } }),
      ev("artifact_loaded", "find", { artifact_id: "A", filename: "contract.pdf", kind: "document" }),
      ev("artifact_loaded", "hear", { artifact_id: "C", filename: "call.wav", kind: "audio" }),
    ]);
    const files = runFiles({ input: { artifacts: { contract: "A", call: "C", spare: "S" } } }, states);
    const by = Object.fromEntries(files.map((f) => [f.id, f]));
    expect(by.A).toMatchObject({ name: "contract", filename: "contract.pdf", kind: "pdf" });
    expect(by.A.readers.map((r) => r.nodeId)).toEqual(["doc", "find"]);
    expect(by.A.readers[0].note).toBe("1/1 pages · native");
    expect(by.C.readers).toHaveLength(1);
    // attached but never read: listed, with no reader and no guessed kind
    expect(by.S).toMatchObject({ name: "spare", readers: [], kind: "" });
  });

  it("lists a file a step loaded even when the input did not name it, and nothing for a text-only run", () => {
    const states = reduceNodeStates({}, [ev("artifact_loaded", "find", { artifact_id: "L", filename: "library.pdf", kind: "document" })]);
    expect(runFiles({ input: { query: "hello" } }, states)).toEqual([
      { name: null, id: "L", filename: "library.pdf", kind: "pdf", readers: [{ nodeId: "find", note: undefined }] },
    ]);
    expect(runFiles({ input: { query: "hello" } }, {})).toEqual([]);
    expect(runFiles({ input: null as never }, {})).toEqual([]);
  });
});
