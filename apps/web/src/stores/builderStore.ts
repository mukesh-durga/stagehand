import { create } from "zustand";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

interface BuilderState {
  selectedNodeId: string | null;
  workflowName: string;
  workflowDescription: string;
  saveStatus: SaveStatus;
  validationErrors: string[];
  /** Input text for the next run (sent as {"query": ...}). */
  runQuery: string;
  /** Optional cost limit for the next run, in USD ("" = server default). */
  runMaxCostUsd: string;
  /** Run limits for this run (empty = server default); see RunConfig. */
  runMaxTokens: string;
  runMaxSeconds: string;
  /** Uploaded artifacts for the next run, by the name steps read them as (input.artifacts). */
  runArtifacts: Record<string, string>;

  setSelectedNodeId: (id: string | null) => void;
  setWorkflowName: (name: string) => void;
  setWorkflowDescription: (description: string) => void;
  setSaveStatus: (status: SaveStatus) => void;
  setValidationErrors: (errors: string[]) => void;
  setRunQuery: (q: string) => void;
  setRunMaxCostUsd: (v: string) => void;
  setRunMaxTokens: (v: string) => void;
  setRunMaxSeconds: (v: string) => void;
  setRunArtifact: (name: string, artifactId: string | null) => void;
  reset: () => void;
}

const initial = {
  selectedNodeId: null,
  workflowName: "",
  workflowDescription: "",
  saveStatus: "idle" as SaveStatus,
  validationErrors: [] as string[],
  runQuery: "",
  runMaxCostUsd: "",
  runMaxTokens: "",
  runMaxSeconds: "",
  runArtifacts: {} as Record<string, string>,
};

export const useBuilderStore = create<BuilderState>((set) => ({
  ...initial,
  setSelectedNodeId: (id) => set({ selectedNodeId: id }),
  setWorkflowName: (workflowName) => set({ workflowName }),
  setWorkflowDescription: (workflowDescription) => set({ workflowDescription }),
  setSaveStatus: (saveStatus) => set({ saveStatus }),
  setValidationErrors: (validationErrors) => set({ validationErrors }),
  setRunQuery: (runQuery) => set({ runQuery }),
  setRunMaxCostUsd: (runMaxCostUsd) => set({ runMaxCostUsd }),
  setRunMaxTokens: (runMaxTokens) => set({ runMaxTokens }),
  setRunMaxSeconds: (runMaxSeconds) => set({ runMaxSeconds }),
  setRunArtifact: (name, artifactId) =>
    set((st) => {
      const next = { ...st.runArtifacts };
      if (artifactId) next[name] = artifactId;
      else delete next[name];
      return { runArtifacts: next };
    }),
  reset: () => set({ ...initial }),
}));
