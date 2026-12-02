import {
  Bot,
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
  /** Tailwind classes for the node's accent (border + icon color). */
  accent: string;
  /** Icon chip classes for the canvas and palette (Phase 32). */
  chip: string;
  /** One-line description for the node palette. */
  description: string;
  defaultConfig: () => WorkflowNodeConfig;
}

export const NODE_META: Record<WorkflowNodeType, NodeMeta> = {
  input: {
    type: "input",
    chip: "bg-sky-500/12 text-sky-300 ring-sky-400/25",
    description: "Entry point: the run input",
    label: "Input",
    icon: LogIn,
    accent: "border-l-sky-500 text-sky-400",
    defaultConfig: () => ({ label: "Input", inputKey: "" }),
  },
  agent: {
    type: "agent",
    chip: "bg-violet/15 text-accent-foreground ring-violet/30",
    description: "An LLM step: prompt, model policy, tool loop",
    label: "Agent",
    icon: Bot,
    accent: "border-l-violet-500 text-violet-400",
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
    chip: "bg-amber-500/12 text-amber-300 ring-amber-400/25",
    description: "A safe, schema-checked tool call",
    label: "Tool",
    icon: Wrench,
    accent: "border-l-amber-500 text-amber-400",
    defaultConfig: () => ({
      label: "Tool",
      toolName: "",
      timeoutMs: 15000,
      maxRetries: 1,
    }),
  },
  router: {
    type: "router",
    chip: "bg-pink-500/12 text-pink-300 ring-pink-400/25",
    description: "Conditional branches on the previous output",
    label: "Router",
    icon: GitBranch,
    accent: "border-l-pink-500 text-pink-400",
    defaultConfig: () => ({ label: "Router", condition: "" }),
  },
  output: {
    type: "output",
    chip: "bg-emerald-500/12 text-emerald-300 ring-emerald-400/25",
    description: "Collects the final result",
    label: "Output",
    icon: LogOut,
    accent: "border-l-emerald-500 text-emerald-400",
    defaultConfig: () => ({ label: "Output", outputKey: "" }),
  },
};

export const NODE_TYPES_ORDER: WorkflowNodeType[] = [
  "input",
  "agent",
  "tool",
  "router",
  "output",
];
