import { describe, expect, it } from "vitest";

import type { ModelCatalog } from "@/types";

import { selectableModels } from "./useModelCatalog";

const catalog = (mode: string, ollama: Partial<ModelCatalog["providers"][number]> = {}): ModelCatalog => ({
  provider_mode: mode,
  routing_policy: "ucb1",
  ucb_exploration_weight: 0.5,
  roles: { cheap: "qwen2.5:0.5b", strong: "qwen2.5:3b", eval: null, judge: null },
  role_status: { cheap: "installed", strong: "installed", eval: null, judge: null },
  providers: [
    { name: "ollama", kind: "local", configured: true, available: true, detail: "",
      models: ["llama3.2:3b", "nomic-embed-text:latest", "qwen2.5:0.5b", "qwen2.5:3b"], ...ollama },
    { name: "openai", kind: "remote", configured: false, available: null, detail: "", models: [] },
    { name: "mock", kind: "builtin", configured: true, available: true, detail: "", models: ["mock-cheap", "mock-strong"] },
  ],
});

describe("selectable models", () => {
  it("lists the installed Ollama chat models (not embedding models) when the worker uses Ollama", () => {
    expect(selectableModels(catalog("ollama"))).toEqual([
      { provider: "ollama", models: ["llama3.2:3b", "qwen2.5:0.5b", "qwen2.5:3b"] },
    ]);
  });
  it("lists the mock models when the worker uses the mock provider", () => {
    expect(selectableModels(catalog("mock"))).toEqual([{ provider: "mock", models: ["mock-cheap", "mock-strong"] }]);
  });
  it("lists nothing to pin when the provider is unreachable", () => {
    expect(selectableModels(catalog("ollama", { available: false, models: [] }))).toEqual([]);
  });
});
