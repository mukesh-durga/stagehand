import "@xyflow/react/dist/style.css";

import {
  addEdge,
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
  type Connection,
  type NodeTypes,
} from "@xyflow/react";
import { AlertCircle, Loader2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import {
  ApiError,
  createRun,
  createWorkflow,
  getWorkflow,
  updateWorkflow,
} from "@/lib/api";
import { executionSummary, type NodeStates } from "@/lib/runTrace";
import { useBuilderStore } from "@/stores/builderStore";
import type {
  TraceEvent,
  WorkflowNodeConfig,
  WorkflowNodeType,
} from "@/types";

import { BuilderTopBar } from "./BuilderTopBar";
import { CustomNode } from "./CustomNode";
import { fromWorkflowGraph, toWorkflowGraph, type BuilderEdge, type BuilderNode } from "./graph";
import { LiveTracePanel } from "./LiveTracePanel";
import { applyNodeStates, decorateEdges } from "./liveRun";
import { NODE_META } from "./nodeMeta";
import { NodeConfigPanel } from "./NodeConfigPanel";
import { NodeSidebar } from "./NodeSidebar";
import { validateWorkflow } from "./validation";
import { useRunTrace } from "../runs/useRunTrace";

const nodeTypes: NodeTypes = {
  input: CustomNode,
  agent: CustomNode,
  tool: CustomNode,
  router: CustomNode,
  output: CustomNode,
};

export function BuilderPage() {
  const { workflowId } = useParams<{ workflowId: string }>();
  const navigate = useNavigate();

  const [nodes, setNodes, onNodesChange] = useNodesState<BuilderNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<BuilderEdge>([]);
  const [loading, setLoading] = useState<boolean>(Boolean(workflowId));
  const [loadError, setLoadError] = useState<string | null>(null);

  const {
    workflowName,
    workflowDescription,
    selectedNodeId,
    setSelectedNodeId,
    setWorkflowName,
    setWorkflowDescription,
    setSaveStatus,
    setValidationErrors,
    reset,
  } = useBuilderStore();

  // Load existing workflow (or start empty for /workflows/new).
  useEffect(() => {
    reset();
    if (!workflowId) {
      setNodes([]);
      setEdges([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    getWorkflow(workflowId)
      .then((wf) => {
        setWorkflowName(wf.name);
        setWorkflowDescription(wf.description ?? "");
        const converted = fromWorkflowGraph(wf.graph);
        setNodes(converted.nodes);
        setEdges(converted.edges);
        setLoadError(null);
      })
      .catch((err) =>
        setLoadError(err instanceof Error ? err.message : "Failed to load workflow."),
      )
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflowId]);

  // --- live run / trace state ---
  const [runId, setRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState<string>("");

  const clearNodeRunStatuses = useCallback(() => {
    setNodes((nds) =>
      nds.map((n) => ({ ...n, data: { ...n.data, runStatus: undefined } })),
    );
  }, [setNodes]);

  // At run start every node waits on its dependencies; parallel branches then
  // show several "running" nodes at once.
  const markAllWaiting = useCallback(() => {
    setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, runStatus: "waiting" } })));
  }, [setNodes]);

  // When a run stops early, nodes that never started are "not run".
  const markUnstarted = useCallback(() => {
    setNodes((nds) =>
      nds.map((n) =>
        n.data.runStatus === "waiting" ? { ...n, data: { ...n.data, runStatus: "not_run" } } : n,
      ),
    );
  }, [setNodes]);

  // Run-level status line from run-level events (node state comes from the
  // trace model below, applied once per frame).
  const handleRunEvents = useCallback(
    (fresh: TraceEvent[]) => {
      for (const event of fresh) {
        const t = event.event_type;
        if (t === "run_recovered") setRunStatus("recovered · running");
        else if (t === "run_started") setRunStatus("running");
        else if (t === "run_completed") setRunStatus("completed");
        else if (t === "run_needs_reconciliation") setRunStatus("needs reconciliation");
        else if (t === "run_cancelled") setRunStatus("cancelled");
        else if (t === "budget_exceeded") setRunStatus("failed · budget exceeded");
        else if (t === "run_failed")
          // Older runs recorded cancellation as run_failed("cancelled: ...").
          setRunStatus((cur) =>
            event.error_message.startsWith("cancelled") ? "cancelled" : cur.startsWith("failed") ? cur : "failed",
          );
      }
    },
    [],
  );

  const trace = useRunTrace(runId, {
    history: false,
    live: runId !== null,
    onEvents: handleRunEvents,
    onStreamStopped: (state) => {
      if (state === "ended" || state === "paused") markUnstarted();
    },
  });

  // Apply node state to the canvas: only changed nodes, at most once per frame.
  const appliedStates = useRef<NodeStates>({});
  useEffect(() => {
    const prev = appliedStates.current;
    if (prev === trace.states) return;
    appliedStates.current = trace.states;
    setNodes((nds) => applyNodeStates(nds, prev, trace.states));
    setEdges((eds) => decorateEdges(eds, trace.states));
  }, [trace.states, setNodes, setEdges]);

  const panelEvents = useMemo(() => trace.events.slice(-500), [trace.events]);
  const panelSummary = useMemo(
    () => executionSummary(null, trace.events, trace.states),
    [trace.events, trace.states],
  );

  const handleRun = useCallback(async () => {
    if (!workflowId) return;
    setRunId(null); // closes the previous run's stream
    clearNodeRunStatuses();
    markAllWaiting();
    setRunStatus("queued");
    try {
      const { runQuery, runMaxCostUsd } = useBuilderStore.getState();
      const maxCost = Number(runMaxCostUsd);
      const run = await createRun(
        workflowId,
        { query: runQuery.trim() || "manual run from builder" },
        runMaxCostUsd.trim() !== "" && Number.isFinite(maxCost) && maxCost > 0 ? { max_cost_usd: maxCost } : undefined,
      );
      setRunId(run.id);
      setRunStatus(run.status);
    } catch (err) {
      clearNodeRunStatuses();
      // 429 = admission control: the queue is full; the message carries retry guidance.
      setRunStatus(err instanceof ApiError && err.status === 429 ? "rejected: queue full" : "failed");
      setValidationErrors([
        err instanceof ApiError ? err.message : "Failed to start run.",
      ]);
    }
  }, [workflowId, clearNodeRunStatuses, markAllWaiting, setValidationErrors]);

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges((eds) =>
        addEdge<BuilderEdge>(
          {
            ...connection,
            id: `edge-${crypto.randomUUID().slice(0, 8)}`,
            data: { condition: "" },
          } as BuilderEdge,
          eds,
        ),
      );
    },
    [setEdges],
  );

  const handleAddNode = useCallback(
    (type: WorkflowNodeType) => {
      const id = `${type}-${crypto.randomUUID().slice(0, 8)}`;
      setNodes((nds) => {
        const count = nds.length;
        const position = {
          x: 80 + (count % 4) * 210,
          y: 80 + Math.floor(count / 4) * 130,
        };
        const node: BuilderNode = {
          id,
          type,
          position,
          data: { config: NODE_META[type].defaultConfig() },
        };
        return [...nds, node];
      });
      setSelectedNodeId(id);
    },
    [setNodes, setSelectedNodeId],
  );

  const handleConfigChange = useCallback(
    (patch: Partial<WorkflowNodeConfig>) => {
      if (!selectedNodeId) return;
      setNodes((nds) =>
        nds.map((n) =>
          n.id === selectedNodeId
            ? { ...n, data: { ...n.data, config: { ...n.data.config, ...patch } } }
            : n,
        ),
      );
    },
    [selectedNodeId, setNodes],
  );

  const handleDeleteNode = useCallback(
    (id: string) => {
      setNodes((nds) => nds.filter((n) => n.id !== id));
      setEdges((eds) => eds.filter((e) => e.source !== id && e.target !== id));
      setSelectedNodeId(null);
    },
    [setNodes, setEdges, setSelectedNodeId],
  );

  const handleSave = useCallback(async () => {
    const graph = toWorkflowGraph(nodes, edges);
    const errors = validateWorkflow(workflowName, graph);
    if (errors.length > 0) {
      setValidationErrors(errors);
      setSaveStatus("idle");
      return;
    }
    setValidationErrors([]);
    setSaveStatus("saving");

    const payload = {
      name: workflowName,
      description: workflowDescription || null,
      graph,
    };

    try {
      if (workflowId) {
        await updateWorkflow(workflowId, payload);
        setSaveStatus("saved");
      } else {
        const created = await createWorkflow(payload);
        setSaveStatus("saved");
        navigate(`/workflows/${created.id}/builder`);
      }
    } catch (err) {
      setSaveStatus("error");
      const message =
        err instanceof ApiError ? err.message : "Failed to save workflow.";
      setValidationErrors([message]);
    }
  }, [
    nodes,
    edges,
    workflowName,
    workflowDescription,
    workflowId,
    navigate,
    setSaveStatus,
    setValidationErrors,
  ]);

  const selectedNode = nodes.find((n) => n.id === selectedNodeId) ?? null;

  return (
    <div className="flex h-full flex-col gap-3">
      <BuilderTopBar
        onSave={() => void handleSave()}
        onBack={() => navigate("/workflows")}
        onRun={() => void handleRun()}
        canRun={Boolean(workflowId)}
      />

      {loadError && (
        <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" />
          {loadError}
        </div>
      )}

      <div className="flex min-h-0 flex-1 gap-3">
        <NodeSidebar onAddNode={handleAddNode} />

        <div className="relative min-w-0 flex-1 overflow-hidden rounded-lg border border-border bg-card">
          {loading ? (
            <div className="flex h-full items-center justify-center text-muted-foreground">
              <Loader2 className="h-5 w-5 animate-spin" />
            </div>
          ) : (
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={(_, node) => setSelectedNodeId(node.id)}
              onPaneClick={() => setSelectedNodeId(null)}
              fitView
              colorMode="dark"
            >
              <Background />
              <Controls />
              <MiniMap pannable zoomable />
            </ReactFlow>
          )}
        </div>

        <NodeConfigPanel
          node={selectedNode}
          onChange={handleConfigChange}
          onDelete={handleDeleteNode}
        />
      </div>

      {runId && (
        <LiveTracePanel
          runId={runId}
          runStatus={runStatus}
          events={panelEvents}
          totalEvents={trace.events.length}
          summary={panelSummary}
          stream={trace.stream}
          streamDetail={trace.streamDetail}
          onRetry={trace.resume}
          onClose={() => setRunId(null)}
        />
      )}
    </div>
  );
}
