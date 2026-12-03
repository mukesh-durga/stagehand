import { describe, expect, it } from "vitest";

import type { WorkflowNodeConfig } from "@/types";

import { artifactNames, incomingKinds, stepEmits, stepReads, stepRequirements } from "./mediaGraph";

const n = (id: string, type: string, config: Record<string, unknown> = {}) =>
  ({ id, type, data: { config: { label: id, ...config } as WorkflowNodeConfig } });

describe("what a step reads and produces", () => {
  it("names the output of each media step, and nothing for other steps", () => {
    expect(stepEmits("transcribe", {} as WorkflowNodeConfig)).toBe("transcript");
    expect(stepEmits("document", {} as WorkflowNodeConfig)).toBe("fields");
    expect(stepEmits("retrieve", {} as WorkflowNodeConfig)).toBe("passages");
    expect(stepEmits("agent", {} as WorkflowNodeConfig)).toBeNull();
  });

  it("a vision step produces JSON only when structured output is on", () => {
    expect(stepEmits("vision", {} as WorkflowNodeConfig)).toBe("text");
    expect(stepEmits("vision", { responseFormat: "json" } as WorkflowNodeConfig)).toBe("json");
  });

  it("reads mirror the API's accepted kinds", () => {
    expect(stepReads("transcribe")).toEqual(["audio"]);
    expect(stepReads("vision")).toEqual(["image", "pdf"]);
    expect(stepReads("agent")).toEqual([]);
  });

  it("lists the artifact names a step reads", () => {
    expect(artifactNames({ artifacts: "call" } as WorkflowNodeConfig)).toEqual(["call"]);
    expect(artifactNames({ artifacts: ["a", "", "b"] } as WorkflowNodeConfig)).toEqual(["a", "b"]);
    expect(artifactNames({} as WorkflowNodeConfig)).toEqual([]);
  });
});

describe("incomingKinds", () => {
  const nodes = [n("hear", "transcribe"), n("doc", "document"), n("see", "vision"), n("plan", "agent"), n("brief", "agent")];
  const edges = [
    { source: "hear", target: "brief" }, { source: "doc", target: "brief" }, { source: "see", target: "brief" },
    { source: "plan", target: "brief" }, { source: "hear", target: "plan" },
  ];

  it("collects distinct kinds from the media steps directly upstream", () => {
    expect(incomingKinds("brief", nodes, edges)).toEqual(["transcript", "fields", "text"]);
    expect(incomingKinds("plan", nodes, edges)).toEqual(["transcript"]);
  });

  it("ignores agents upstream and unknown sources", () => {
    expect(incomingKinds("hear", nodes, edges)).toEqual([]);
    expect(incomingKinds("brief", nodes, [{ source: "gone", target: "brief" }])).toEqual([]);
  });
});

describe("stepRequirements", () => {
  const caps = (type: string, config: Record<string, unknown> = {}) =>
    stepRequirements(type as never, config as WorkflowNodeConfig).map((r) => r.capability);

  it("a document step needs the readers its mode uses, plus structured output", () => {
    expect(caps("document", { mode: "auto" })).toEqual(["text_extraction", "ocr", "structured_output"]);
    expect(caps("document", { mode: "native" })).toEqual(["text_extraction", "structured_output"]);
    expect(caps("document", { mode: "ocr" })).toEqual(["ocr", "structured_output"]);
    expect(caps("document", { mode: "vision" })).toEqual(["image_understanding", "structured_output"]);
    expect(caps("document", { mode: "combined" })).toEqual(["text_extraction", "ocr", "image_understanding", "structured_output"]);
  });

  it("vision, speech and retrieval each need one verified capability; other steps none", () => {
    expect(caps("vision")).toEqual(["image_understanding"]);
    expect(caps("transcribe")).toEqual(["audio_transcription"]);
    expect(caps("retrieve")).toEqual(["embedding"]);
    expect(caps("agent")).toEqual([]);
  });
});
