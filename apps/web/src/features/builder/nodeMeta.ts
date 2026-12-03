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
  /** Sets --kind for this node type (index.css); children use text-kind, bg-kind/15, border-kind/40. */
  kind: string;
  /** Icon chip classes for the canvas and palette (carries the kind). */
  chip: string;
  /** One-line description for the node palette. */
  description: string;
  defaultConfig: () => WorkflowNodeConfig;
}

export const NODE_META: Record<WorkflowNodeType, NodeMeta> = {
  input: {
    type: "input",
    kind: "kind-input",
    chip: "kind-input bg-kind/[0.14] text-kind ring-kind/30",
    description: "Entry point: the run input",
    label: "Input",
    icon: LogIn,
    defaultConfig: () => ({ label: "Input", inputKey: "" }),
  },
  agent: {
    type: "agent",
    kind: "kind-agent",
    chip: "kind-agent bg-kind/[0.14] text-kind ring-kind/30",
    description: "An LLM step: prompt, model policy, tool loop",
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
    label: "Router",
    icon: GitBranch,
    defaultConfig: () => ({ label: "Router", condition: "" }),
  },
  output: {
    type: "output",
    kind: "kind-output",
    chip: "kind-output bg-kind/[0.14] text-kind ring-kind/30",
    description: "Collects the final result",
    label: "Output",
    icon: LogOut,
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
