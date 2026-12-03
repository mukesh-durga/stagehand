import { useEffect, useState } from "react";

import { getModelCatalog } from "@/lib/api";
import type { ModelCatalog } from "@/types";

// One request per page load: the catalog only changes when the server restarts.
let cached: Promise<ModelCatalog | null> | null = null;

/** GET /models, shared by every caller; null while loading or if unavailable. */
export function useModelCatalog(): ModelCatalog | null {
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  useEffect(() => {
    let live = true;
    cached ??= getModelCatalog()
      .then((c) => {
        // The configured provider was unreachable (e.g. Ollama busy loading a
        // model): use this answer, but ask again on the next mount.
        if (c.providers.some((p) => p.name === c.provider_mode && p.available === false)) cached = null;
        return c;
      })
      .catch(() => {
        cached = null; // retry on the next mount
        return null;
      });
    void cached.then((c) => {
      if (live) setCatalog(c);
    });
    return () => {
      live = false;
    };
  }, []);
  return catalog;
}

/** Models an agent can call: installed chat models of the configured provider. */
export function selectableModels(catalog: ModelCatalog | null): { provider: string; models: string[] }[] {
  if (!catalog) return [];
  return catalog.providers
    .filter((p) => p.configured && p.available !== false && p.models.length > 0)
    .filter((p) => p.name === catalog.provider_mode || (catalog.provider_mode === "auto" && p.name === "mock"))
    .map((p) => ({ provider: p.name, models: p.models.filter((m) => !/embed/i.test(m)) }))
    .filter((g) => g.models.length > 0);
}
