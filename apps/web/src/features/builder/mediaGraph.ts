import type { DataKind } from "@/features/media/modality";
import type { WorkflowNode, WorkflowNodeConfig, WorkflowNodeType } from "@/types";

import { MEDIA_ACCEPTS, MEDIA_NODE_TYPES } from "./nodeMeta";

/**
 * What each step type reads and what it hands to the next step. This is a
 * description for the canvas (icons on nodes and edges); it does not change
 * what can be connected or how a workflow runs.
 */
export function stepEmits(type: WorkflowNodeType, config: WorkflowNodeConfig): DataKind | null {
  switch (type) {
    case "vision": return config.responseFormat !== undefined ? "json" : "text";
    case "document": return "fields";
    case "transcribe": return "transcript";
    case "retrieve": return "passages";
    default: return null;
  }
}

/** The file kinds a media step can read, as data kinds. */
export function stepReads(type: WorkflowNodeType): DataKind[] {
  return (MEDIA_ACCEPTS[type] ?? []) as DataKind[];
}

export interface ArtifactSlot {
  name: string;
  /** Artifact kinds every step reading this name accepts ("pdf" = a PDF document). */
  accepts: string[];
  steps: string[];
}

/** The input.artifacts names the graph's media steps read. A step naming none reads every artifact ("file"). */
export function artifactSlots(nodes: Pick<WorkflowNode, "id" | "type" | "config">[]): ArtifactSlot[] {
  const slots = new Map<string, ArtifactSlot>();
  for (const n of nodes) {
    if (!MEDIA_NODE_TYPES.has(n.type)) continue;
    const raw = n.config.artifacts;
    const names = (Array.isArray(raw) ? raw : raw ? [raw] : []).filter(Boolean);
    if (names.length === 0 && n.type === "retrieve") continue; // retrieve may search the library or nothing
    for (const name of names.length ? names : ["file"]) {
      const cur = slots.get(name);
      const acc = MEDIA_ACCEPTS[n.type];
      if (cur) {
        cur.accepts = cur.accepts.filter((k) => acc.includes(k));
        cur.steps.push(n.id);
      } else slots.set(name, { name, accepts: [...acc], steps: [n.id] });
    }
  }
  return [...slots.values()];
}

/** Names a media step reads, as written in its config ("" and [] mean every file of the run). */
export function artifactNames(config: WorkflowNodeConfig): string[] {
  const raw = config.artifacts;
  return (Array.isArray(raw) ? raw : raw ? [raw] : []).filter(Boolean);
}

/**
 * The data kinds arriving at a node from the media steps directly upstream.
 * Two or more mean different modalities converge here.
 */
export function incomingKinds(
  nodeId: string,
  nodes: readonly { id: string; type?: string; data: { config: WorkflowNodeConfig } }[],
  edges: readonly { source: string; target: string }[],
): DataKind[] {
  const out: DataKind[] = [];
  for (const e of edges) {
    if (e.target !== nodeId) continue;
    const src = nodes.find((n) => n.id === e.source);
    if (!src) continue;
    const kind = stepEmits(src.type as WorkflowNodeType, src.data.config);
    if (kind && !out.includes(kind)) out.push(kind);
  }
  return out;
}

export interface StepRequirement {
  /** Capability id as reported by GET /models/capabilities. */
  capability: string;
  label: string;
}

/**
 * The verified capabilities a media step needs before it can run. Mirrors
 * the worker's capability router for display; the worker decides at run time.
 */
export function stepRequirements(type: WorkflowNodeType, config: WorkflowNodeConfig): StepRequirement[] {
  switch (type) {
    case "vision":
      return [{ capability: "image_understanding", label: "Image understanding" }];
    case "document": {
      const mode = config.mode ?? "auto";
      const reqs: StepRequirement[] = [];
      if (mode !== "vision" && mode !== "ocr") reqs.push({ capability: "text_extraction", label: "PDF text layer" });
      if (mode === "auto" || mode === "ocr" || mode === "combined") reqs.push({ capability: "ocr", label: "OCR for scans" });
      if (mode === "vision" || mode === "combined") reqs.push({ capability: "image_understanding", label: "Image understanding" });
      reqs.push({ capability: "structured_output", label: "Structured output (field extraction)" });
      return reqs;
    }
    case "transcribe":
      return [{ capability: "audio_transcription", label: "Speech transcription" }];
    case "retrieve":
      return [{ capability: "embedding", label: "Text embeddings" }];
    default:
      return [];
  }
}
