import { describe, expect, it } from "vitest";

import type { WorkflowNode } from "@/types";

import { artifactSlots } from "./RunArtifacts";

const node = (id: string, type: WorkflowNode["type"], config: Record<string, unknown> = {}) =>
  ({ id, type, config: { label: id, ...config } }) as Pick<WorkflowNode, "id" | "type" | "config">;

describe("artifactSlots", () => {
  it("collects the names media steps read, intersecting what they accept", () => {
    const slots = artifactSlots([
      node("in", "input"),
      node("see", "vision", { artifacts: "screenshot" }),
      node("doc", "document", { artifacts: ["contract", "screenshot"] }),
      node("hear", "transcribe", { artifacts: "call" }),
      node("agent", "agent", { artifacts: "ignored" }),
    ]);
    const by = Object.fromEntries(slots.map((s) => [s.name, s]));
    expect(Object.keys(by).sort()).toEqual(["call", "contract", "screenshot"]);
    // vision accepts image|pdf, document accepts pdf|image|text: both must accept the shared name
    expect(by.screenshot.accepts.sort()).toEqual(["image", "pdf"]);
    expect(by.screenshot.steps).toEqual(["see", "doc"]);
    expect(by.call.accepts).toEqual(["audio"]);
  });

  it("gives an unnamed step a default 'file' slot, but not retrieve (it may search the library)", () => {
    const slots = artifactSlots([node("see", "vision"), node("find", "retrieve", { scope: "library" })]);
    expect(slots.map((s) => s.name)).toEqual(["file"]);
  });

  it("is empty for a text-only workflow", () => {
    expect(artifactSlots([node("in", "input"), node("a", "agent"), node("out", "output")])).toEqual([]);
  });
});
