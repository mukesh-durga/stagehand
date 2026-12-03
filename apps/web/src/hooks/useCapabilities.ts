import { useEffect, useState } from "react";

import { getModelCapabilities, listCredentials } from "@/lib/api";
import type { ModelCapabilities, ProviderCredential } from "@/types";

let cached: Promise<ModelCapabilities | null> | null = null;

/** GET /models/capabilities, shared per page load; null while loading or unavailable. */
export function useCapabilities(): ModelCapabilities | null {
  const [caps, setCaps] = useState<ModelCapabilities | null>(null);
  useEffect(() => {
    let live = true;
    cached ??= getModelCapabilities().catch(() => {
      cached = null;
      return null;
    });
    void cached.then((c) => {
      if (live) setCaps(c);
    });
    return () => {
      live = false;
    };
  }, []);
  return caps;
}

/** Models whose capability passed a recorded probe (never inferred from the name). */
export function verifiedModels(caps: ModelCapabilities | null, capability: string): string[] {
  return (caps?.models ?? [])
    .filter((m) => m.kind === "model" && m.available && m.capabilities[capability] === "verified")
    .map((m) => m.model);
}

/** The signed-in user's provider credentials (active ones first); [] until loaded. */
export function useCredentials(): ProviderCredential[] {
  const [creds, setCreds] = useState<ProviderCredential[]>([]);
  useEffect(() => {
    let live = true;
    listCredentials()
      .then((c) => {
        if (live) setCreds([...c].sort((a, b) => Number(b.status === "active") - Number(a.status === "active")));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return creds;
}
