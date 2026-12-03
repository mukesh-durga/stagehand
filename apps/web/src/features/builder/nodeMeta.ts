import {
  AudioLines,
  Bot,
  Eye,
  FileText,
  TextSearch,
  GitBranch,
  LogIn,
  LogOut,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import type { WorkflowNodeConfig, WorkflowNodeType } from "@/types";

interface NodeMeta {
  type: WorkflowNodeType;
  label: string;
  icon: LucideIcon;
  /** Sets --kind for this node type (index.css); children use text-kind, bg-kind/15, border-kind/40. */
  kind: string;
  /** Icon chip classes for the canvas and palette (carries the kind). */
  chip: string;
  /** One-line description for the node palette. */
  description: string;
  /** Palette group: core control flow, or steps that read uploaded media. */
  group: "core" | "media";
  defaultConfig: () => WorkflowNodeConfig;
}

export const NODE_META: Record<WorkflowNodeType, NodeMeta> = {
  input: {
    type: "input",
    kind: "kind-input",
    chip: "kind-input bg-kind/[0.14] text-kind ring-kind/30",
    description: "Entry point: the run input",
    group: "core",
    label: "Input",
    icon: LogIn,
    defaultConfig: () => ({ label: "Input", inputKey: "" }),
  },
  agent: {
    type: "agent",
    kind: "kind-agent",
    chip: "kind-agent bg-kind/[0.14] text-kind ring-kind/30",
    description: "An LLM step: prompt, model policy, tool loop",
    group: "core",
    label: "Agent",
    icon: Bot,
    defaultConfig: () => ({
      label: "Agent",
      prompt: "",
      modelPolicy: "adaptive",
      allowedTools: [],
      maxRetries: 2,
      timeoutMs: 30000,
    }),
  },
  tool: {
    type: "tool",
    kind: "kind-tool",
    chip: "kind-tool bg-kind/[0.14] text-kind ring-kind/30",
    description: "A safe, schema-checked tool call",
    group: "core",
    label: "Tool",
    icon: Wrench,
    defaultConfig: () => ({
      label: "Tool",
      toolName: "",
      timeoutMs: 15000,
      maxRetries: 1,
    }),
  },
  router: {
    type: "router",
    kind: "kind-router",
    chip: "kind-router bg-kind/[0.14] text-kind ring-kind/30",
    description: "Conditional branches on the previous output",
    group: "core",
    label: "Router",
    icon: GitBranch,
    defaultConfig: () => ({ label: "Router", condition: "" }),
  },
  output: {
    type: "output",
    kind: "kind-output",
    chip: "kind-output bg-kind/[0.14] text-kind ring-kind/30",
    description: "Collects the final result",
    group: "core",
    label: "Output",
    icon: LogOut,
    defaultConfig: () => ({ label: "Output", outputKey: "" }),
  },
  vision: {
    type: "vision",
    kind: "kind-media",
    chip: "kind-media bg-kind/[0.14] text-kind ring-kind/30",
    description: "Ask a vision model about images or PDF pages",
    group: "media",
    label: "Vision",
    icon: Eye,
    defaultConfig: () => ({ label: "Vision", artifacts: "", prompt: "", maxTokens: 256, resourceMode: "free_only" }),
  },
  document: {
    type: "document",
    kind: "kind-media",
    chip: "kind-media bg-kind/[0.14] text-kind ring-kind/30",
    description: "Extract fields from PDFs or scans, with page evidence",
    group: "media",
    label: "Document",
    icon: FileText,
    defaultConfig: () => ({
      label: "Document",
      artifacts: "",
      mode: "auto",
      fields: [{ name: "title", type: "string", description: "" }],
      resourceMode: "free_only",
    }),
  },
  transcribe: {
    type: "transcribe",
    kind: "kind-media",
    chip: "kind-media bg-kind/[0.14] text-kind ring-kind/30",
    description: "Speech to text with timestamps (whisper.cpp, local)",
    group: "media",
    label: "Transcribe",
    icon: AudioLines,
    defaultConfig: () => ({ label: "Transcribe", artifacts: "", language: "auto" }),
  },
  retrieve: {
    type: "retrieve",
    kind: "kind-media",
    chip: "kind-media bg-kind/[0.14] text-kind ring-kind/30",
    description: "Semantic search over the run's documents, with citations",
    group: "media",
    label: "Retrieve",
    icon: TextSearch,
    defaultConfig: () => ({ label: "Retrieve", artifacts: [], query: "{{text}}", topK: 4, minScore: 0.3 }),
  },
};

export const NODE_TYPES_ORDER: WorkflowNodeType[] = [
  "input",
  "agent",
  "tool",
  "router",
  "output",
  "vision",
  "document",
  "transcribe",
  "retrieve",
];

/** Steps that read uploaded artifacts (their config names them in `artifacts`). */
export const MEDIA_NODE_TYPES = new Set<WorkflowNodeType>(["vision", "document", "transcribe", "retrieve"]);

/** Artifact kinds each media step can read (mirrors the API's STEP_ACCEPTS; "pdf" = a PDF document). */
export const MEDIA_ACCEPTS: Record<string, string[]> = {
  vision: ["image", "pdf"],
  document: ["pdf", "image", "text"],
  transcribe: ["audio"],
  retrieve: ["pdf", "image", "text", "audio"],
};
