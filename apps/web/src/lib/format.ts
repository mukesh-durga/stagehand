/**
 * Cost display. Local inference (Ollama) costs nothing and is shown as such,
 * never as metered spending; mock-provider costs are labelled simulated.
 * Sources come from the worker's pricing (`metadata_json.cost_source`).
 */
export type CostKind = "none" | "local" | "simulated" | "priced" | "mixed";

export function costKindOf(sources: Iterable<unknown>): CostKind {
  const kinds = new Set<CostKind>();
  for (const s of sources) {
    if (s === undefined || s === null || s === "") continue;
    kinds.add(s === "local_compute" ? "local" : s === "simulated" ? "simulated" : "priced");
  }
  if (kinds.size === 0) return "none";
  return kinds.size === 1 ? [...kinds][0] : "mixed";
}

export function usd(v: number): string {
  if (v === 0) return "$0";
  if (v < 0.0001) return "<$0.0001";
  return v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;
}

/** "free · local", "$0.0012 simulated", "$0.03", or "—" when unknown. */
export function formatCost(v: number | null | undefined, kind: CostKind = "none"): string {
  if (v == null) return "—";
  if (kind === "local" && v === 0) return "free · local";
  if (kind === "simulated") return `${usd(v)} simulated`;
  return usd(v);
}

export function eventCostKind(e: { metadata_json?: Record<string, unknown> }): CostKind {
  return costKindOf([e.metadata_json?.cost_source]);
}
