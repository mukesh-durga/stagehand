import "@xyflow/react/dist/style.css";

import { Background, BackgroundVariant, ReactFlow, type NodeTypes } from "@xyflow/react";
import { Loader2 } from "lucide-react";
import { memo, useEffect, useMemo, useState } from "react";

import { STATE_TONES, StatusDot, type ExecState } from "@/components/ui/status";
import { getWorkflowVersions } from "@/lib/api";
import type { NodeStates } from "@/lib/runTrace";
import type { WorkflowRun } from "@/types";

import { CustomNode } from "../builder/CustomNode";
import { fromWorkflowGraph, type BuilderEdge, type BuilderNode } from "../builder/graph";
import { applyNodeStates, decorateEdges } from "../builder/liveRun";

const nodeTypes: NodeTypes = { input: CustomNode, agent: CustomNode, tool: CustomNode, router: CustomNode, output: CustomNode };
const LEGEND: ExecState[] = ["running", "completed", "recovered", "retrying", "failed", "skipped", "reconciliation"];

/**
 * The run's own workflow version as a read-only canvas, coloured by live node
 * state: the branch a router took is highlighted, skipped branches are dashed,
 * edges into running nodes flow. Clicking a node inspects it.
 */
export const RunGraph = memo(function RunGraph({ run, states, selected, onSelect }: {
  run: WorkflowRun; states: NodeStates; selected: string | null; onSelect: (nodeId: string) => void;
}) {
  const [base, setBase] = useState<{ nodes: BuilderNode[]; edges: BuilderEdge[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getWorkflowVersions(run.workflow_id)
      .then((versions) => {
        if (!live) return;
        const v = versions.find((x) => x.id === run.workflow_version_id);
        if (v) setBase(fromWorkflowGraph(v.graph));
        else setError("The workflow version for this run is not available.");
      })
      .catch(() => live && setError("Could not load the workflow graph for this run."));
    return () => { live = false; };
  }, [run.workflow_id, run.workflow_version_id]);

  const nodes = useMemo(() => {
    if (!base) return [];
    return applyNodeStates(base.nodes, {}, states).map((n) => ({ ...n, selected: n.id === selected, draggable: false, connectable: false }));
  }, [base, states, selected]);
  const edges = useMemo(() => (base ? decorateEdges(base.edges, states) : []), [base, states]);

  return (
    <div className="flex flex-col gap-2" data-testid="run-graph">
      <div className="relative h-[340px] overflow-hidden rounded-lg border border-border bg-surface-sunken">
        {error ? (
          <p className="flex h-full items-center justify-center px-6 text-center text-sm text-subtle">{error}</p>
        ) : !base ? (
          <div className="flex h-full items-center justify-center text-subtle"><Loader2 className="size-5 animate-spin" /></div>
        ) : (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodeClick={(_, n) => onSelect(n.id)}
            nodesConnectable={false}
            nodesDraggable={false}
            edgesFocusable={false}
            fitView
            fitViewOptions={{ padding: 0.18, maxZoom: 1.1 }}
            minZoom={0.2}
            colorMode="dark"
            proOptions={{ hideAttribution: true }}
          >
            <Background variant={BackgroundVariant.Dots} gap={20} size={1.2} color="hsl(var(--border-strong))" />
          </ReactFlow>
        )}
      </div>
      <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-2xs text-subtle" aria-label="Node state legend">
        {LEGEND.map((s) => (
          <li key={s} className="flex items-center gap-1.5"><StatusDot state={s} className="size-1.5" />{STATE_TONES[s].label}</li>
        ))}
        <li className="flex items-center gap-1.5"><span className="h-px w-4 border-t-2 border-success" />branch taken</li>
        <li className="flex items-center gap-1.5"><span className="h-px w-4 border-t-2 border-dashed border-border-strong" />not taken</li>
      </ul>
    </div>
  );
});
