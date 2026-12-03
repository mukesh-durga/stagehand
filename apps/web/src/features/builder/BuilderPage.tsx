import "@xyflow/react/dist/style.css";

import {
  addEdge,
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
  BackgroundVariant,
  type Connection,
  type NodeTypes,
  type ReactFlowInstance,
} from "@xyflow/react";
import { AlertCircle, Loader2, MousePointerClick } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { Dialog } from "@/components/ui/dialog";
import { Kbd } from "@/components/ui/kbd";
import {
  ApiError,
  cancelRun,
  createRun,
  createWorkflow,
  getWorkflow,
  getWorkflowVersions,
  updateWorkflow,
} from "@/lib/api";
import { executionSummary, type NodeStates } from "@/lib/runTrace";
import { useBuilderStore } from "@/stores/builderStore";
import type {
  QuotaExceededBody,
  TraceEvent,
  WorkflowNodeConfig,
  WorkflowNodeType,
  WorkflowVersion,
} from "@/types";

import { BuilderTopBar } from "./BuilderTopBar";
import { CanvasMenu, type CanvasMenuTarget } from "./CanvasMenu";
import { CustomNode } from "./CustomNode";
import { fromWorkflowGraph, toWorkflowGraph, type BuilderEdge, type BuilderNode } from "./graph";
import { LiveTracePanel } from "./LiveTracePanel";
import { applyNodeStates, decorateEdges } from "./liveRun";
import { edgeTypes } from "./FlowEdge";
import { NODE_META, NODE_TYPES_ORDER } from "./nodeMeta";
import { NodeConfigPanel } from "./NodeConfigPanel";
import { artifactSlots } from "./RunArtifacts";
import { NODE_DRAG_MIME, NodeSidebar } from "./NodeSidebar";
import { validateWorkflow } from "./validation";
import { useRunTrace } from "../runs/useRunTrace";

const nodeTypes: NodeTypes = {
  input: CustomNode,
  agent: CustomNode,
  tool: CustomNode,
  router: CustomNode,
  output: CustomNode,
  vision: CustomNode,
  document: CustomNode,
  transcribe: CustomNode,
  retrieve: CustomNode,
};

function quotaBody(body: unknown): QuotaExceededBody | null {
  const b = body as Partial<QuotaExceededBody> | null;
  return b && typeof b === "object" && b.quota && Array.isArray(b.options) ? (b as QuotaExceededBody) : null;
}

/** Run statuses during which the builder offers Stop instead of a fresh Run. */
const ACTIVE_RUN = new Set(["queued", "running", "recovered · running", "cancelling"]);

const SHORTCUTS: [string[], string][] = [
  [["mod", "S"], "Save the workflow (creates a new version)"],
  [["mod", "↵"], "Run with the current run input"],
  [["1", "–", "5"], "Add Input, Agent, Tool, Router or Output"],
  [["6", "–", "9"], "Add Vision, Document, Transcribe or Retrieve"],
  [["mod", "D"], "Duplicate the selected node"],
  [["⌫"], "Delete the selected node or edge"],
  [["F"], "Fit the graph to the view"],
  [["Right-click"], "Open the menu for a node or for the canvas"],
  [["Esc"], "Clear the selection"],
  [["?"], "Show these shortcuts"],
];

const isTyping = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

/** Graph + metadata as saved; compared to detect unsaved edits. */
const snapshotOf = (name: string, description: string, nodes: BuilderNode[], edges: BuilderEdge[]) =>
  JSON.stringify([name, description, toWorkflowGraph(nodes, edges)]);

export function BuilderPage() {
  const { workflowId } = useParams<{ workflowId: string }>();
  const navigate = useNavigate();

  const [nodes, setNodes, onNodesChange] = useNodesState<BuilderNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<BuilderEdge>([]);
  const [loading, setLoading] = useState<boolean>(Boolean(workflowId));
  const [loadError, setLoadError] = useState<string | null>(null);
  const [versions, setVersions] = useState<WorkflowVersion[]>([]);
  const [loadedVersion, setLoadedVersion] = useState<number | null>(null);
  const [savedSnapshot, setSavedSnapshot] = useState<string | null>(null);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const flow = useRef<ReactFlowInstance<BuilderNode, BuilderEdge> | null>(null);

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
    setVersions([]);
    setLoadedVersion(null);
    if (!workflowId) {
      setNodes([]);
      setEdges([]);
      setSavedSnapshot(snapshotOf("", "", [], []));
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
        setLoadedVersion(wf.current_version_number);
        setSavedSnapshot(snapshotOf(wf.name, wf.description ?? "", converted.nodes, converted.edges));
        setLoadError(null);
      })
      .catch((err) =>
        setLoadError(err instanceof Error ? err.message : "Failed to load workflow."),
      )
      .finally(() => setLoading(false));
    getWorkflowVersions(workflowId).then(setVersions).catch(() => setVersions([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflowId]);

  // Live validation and unsaved-change tracking.
  const graph = useMemo(() => toWorkflowGraph(nodes, edges), [nodes, edges]);
  const liveIssues = useMemo(() => validateWorkflow(workflowName, graph), [workflowName, graph]);
  const slots = useMemo(() => artifactSlots(graph.nodes), [graph]);
  const dirty = savedSnapshot !== null && snapshotOf(workflowName, workflowDescription, nodes, edges) !== savedSnapshot;

  const handleSelectVersion = useCallback(
    (versionNumber: number) => {
      const v = versions.find((x) => x.version_number === versionNumber);
      if (!v) return;
      const converted = fromWorkflowGraph(v.graph);
      setNodes(converted.nodes);
      setEdges(converted.edges);
      setLoadedVersion(versionNumber);
      setSelectedNodeId(null);
      requestAnimationFrame(() => flow.current?.fitView({ padding: 0.2, duration: 300 }));
    },
    [versions, setNodes, setEdges, setSelectedNodeId],
  );

  // --- live run / trace state ---
  const [runId, setRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState<string>("");

  // The live panel changes the canvas height; refit so the graph stays centred
  // (otherwise it sits under the minimap).
  const livePanelOpen = runId !== null;
  const firstLayout = useRef(true);
  useEffect(() => {
    if (firstLayout.current) { firstLayout.current = false; return; }
    const id = requestAnimationFrame(() => flow.current?.fitView({ padding: 0.2, maxZoom: 1.2, duration: 200 }));
    return () => cancelAnimationFrame(id);
  }, [livePanelOpen]);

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
      const { runQuery, runMaxCostUsd, runMaxTokens, runMaxSeconds, runArtifacts } = useBuilderStore.getState();
      const positive = (v: string) => {
        const n = Number(v);
        return v.trim() !== "" && Number.isFinite(n) && n > 0 ? n : undefined;
      };
      const limits = {
        max_cost_usd: positive(runMaxCostUsd),
        max_tokens: positive(runMaxTokens) && Math.floor(positive(runMaxTokens)!),
        max_runtime_seconds: positive(runMaxSeconds) && Math.ceil(positive(runMaxSeconds)!),
      };
      const config = Object.fromEntries(Object.entries(limits).filter(([, v]) => v !== undefined));
      // Only the names this graph reads are sent (as artifact ids, never content).
      const wanted = new Set(slots.map((s) => s.name));
      const artifacts = Object.fromEntries(Object.entries(runArtifacts).filter(([k]) => wanted.has(k)));
      const run = await createRun(
        workflowId,
        {
          query: runQuery.trim() || "manual run from builder",
          ...(Object.keys(artifacts).length ? { artifacts } : {}),
        },
        Object.keys(config).length ? config : undefined,
      );
      setRunId(run.id);
      setRunStatus((cur) => (cur === "queued" ? run.status : cur));
    } catch (err) {
      clearNodeRunStatuses();
      // 429 is either a daily quota (body.quota, with reset time and options) or
      // admission control (the queue is full); both messages carry retry guidance.
      const quota = err instanceof ApiError && err.status === 429 ? quotaBody(err.body) : null;
      setRunStatus(err instanceof ApiError && err.status === 429 ? (quota ? "rejected: quota" : "rejected: queue full") : "failed");
      setValidationErrors(
        quota
          ? [quota.detail, ...quota.options.map((o) => `Option: ${o.label}`)]
          : [err instanceof ApiError ? err.message : "Failed to start run."],
      );
    }
  }, [workflowId, clearNodeRunStatuses, markAllWaiting, setValidationErrors, slots]);

  const handleCancelRun = useCallback(async () => {
    if (!runId) return;
    setCancelling(true);
    try {
      await cancelRun(runId);
      setRunStatus((cur) => (ACTIVE_RUN.has(cur) ? "cancelling" : cur));
    } catch (err) {
      setValidationErrors([err instanceof ApiError ? err.message : "Failed to cancel the run."]);
    } finally {
      setCancelling(false);
    }
  }, [runId, setValidationErrors]);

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
    (type: WorkflowNodeType, at?: { x: number; y: number }) => {
      const id = `${type}-${crypto.randomUUID().slice(0, 8)}`;
      setNodes((nds) => {
        const count = nds.length;
        const position = at ?? {
          x: 80 + (count % 4) * 210,
          y: 80 + Math.floor(count / 4) * 130,
        };
        const node: BuilderNode = {
          id,
          type,
          position,
          selected: true,
          data: { config: NODE_META[type].defaultConfig() },
        };
        return [...nds.map((n) => (n.selected ? { ...n, selected: false } : n)), node];
      });
      setSelectedNodeId(id);
    },
    [setNodes, setSelectedNodeId],
  );

  // Drag from the palette, drop on the canvas at the pointer.
  const onDragOver = useCallback((e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes(NODE_DRAG_MIME)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  }, []);
  const onDrop = useCallback(
    (e: React.DragEvent) => {
      const type = e.dataTransfer.getData(NODE_DRAG_MIME) as WorkflowNodeType;
      if (!type || !(type in NODE_META) || !flow.current) return;
      e.preventDefault();
      const p = flow.current.screenToFlowPosition({ x: e.clientX, y: e.clientY });
      handleAddNode(type, { x: p.x - 94, y: p.y - 24 });
    },
    [handleAddNode],
  );

  const handleDuplicate = useCallback((nodeId?: string) => {
    const src = nodes.find((n) => n.id === (nodeId ?? selectedNodeId));
    if (!src) return;
    const id = `${src.type}-${crypto.randomUUID().slice(0, 8)}`;
    setNodes((nds) => [
      ...nds.map((n) => (n.selected ? { ...n, selected: false } : n)),
      {
        id,
        type: src.type,
        position: { x: src.position.x + 32, y: src.position.y + 32 },
        selected: true,
        data: { config: structuredClone(src.data.config) },
      },
    ]);
    setSelectedNodeId(id);
  }, [nodes, selectedNodeId, setNodes, setSelectedNodeId]);

  // Right-click menu, positioned inside the canvas box.
  const canvasBox = useRef<HTMLDivElement>(null);
  const [menu, setMenu] = useState<CanvasMenuTarget | null>(null);
  const openMenu = useCallback((e: MouseEvent | React.MouseEvent, nodeId?: string) => {
    const box = canvasBox.current?.getBoundingClientRect();
    if (!box) return;
    e.preventDefault();
    const p = flow.current?.screenToFlowPosition({ x: e.clientX, y: e.clientY });
    setMenu({ x: e.clientX - box.left, y: e.clientY - box.top, nodeId, flow: p ? { x: p.x - 94, y: p.y - 24 } : undefined });
  }, []);
  const closeMenu = useCallback(() => setMenu(null), []);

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
        const saved = await updateWorkflow(workflowId, payload);
        setSavedSnapshot(snapshotOf(workflowName, workflowDescription, nodes, edges));
        setLoadedVersion(saved.current_version_number);
        setSaveStatus("saved");
        getWorkflowVersions(workflowId).then(setVersions).catch(() => undefined);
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
  const runActive = runId !== null && ACTIVE_RUN.has(runStatus);

  // Keyboard shortcuts. Modifier shortcuts work everywhere; single keys only
  // when focus is not in a field.
  const keys = useRef({ handleSave, handleRun, handleAddNode, handleDuplicate, runActive, canRun: Boolean(workflowId) });
  keys.current = { handleSave, handleRun, handleAddNode, handleDuplicate, runActive, canRun: Boolean(workflowId) };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const k = keys.current;
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "s") {
        e.preventDefault();
        void k.handleSave();
      } else if (mod && e.key === "Enter") {
        e.preventDefault();
        if (k.canRun && !k.runActive) void k.handleRun();
      } else if (mod && e.key.toLowerCase() === "d" && !isTyping(e.target)) {
        e.preventDefault();
        k.handleDuplicate();
      } else if (!mod && !e.altKey && !isTyping(e.target)) {
        if (e.key === "?") setShortcutsOpen(true);
        else if (e.key === "Escape") setSelectedNodeId(null);
        else if (e.key === "f" || e.key === "F") flow.current?.fitView({ padding: 0.2, duration: 300 });
        else if (/^[1-9]$/.test(e.key)) k.handleAddNode(NODE_TYPES_ORDER[Number(e.key) - 1]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setSelectedNodeId]);

  return (
    <div className="flex flex-col gap-3 lg:h-full">
      <BuilderTopBar
        onSave={() => void handleSave()}
        onBack={() => navigate("/workflows")}
        onRun={() => void handleRun()}
        onCancelRun={() => void handleCancelRun()}
        onShowShortcuts={() => setShortcutsOpen(true)}
        onSelectVersion={handleSelectVersion}
        canRun={Boolean(workflowId)}
        runActive={runActive}
        cancelling={cancelling}
        issues={liveIssues}
        dirty={dirty}
        versions={versions}
        loadedVersion={loadedVersion}
        artifactSlots={slots}
      />

      {loadError && (
        <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" />
          {loadError}
        </div>
      )}

      <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row">
        <NodeSidebar onAddNode={handleAddNode} />

        <div ref={canvasBox} className="canvas-surface relative h-[60vh] min-h-[22rem] min-w-0 flex-none overflow-hidden rounded-xl border border-border shadow-panel lg:h-auto lg:min-h-0 lg:flex-1" onDragOver={onDragOver} onDrop={onDrop}>
          {loading ? (
            <div className="flex h-full items-center justify-center text-muted-foreground">
              <Loader2 className="h-5 w-5 animate-spin" />
            </div>
          ) : (
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={(_, node) => setSelectedNodeId(node.id)}
              onPaneClick={() => setSelectedNodeId(null)}
              onNodeContextMenu={(e, node) => { setSelectedNodeId(node.id); openMenu(e, node.id); }}
              onPaneContextMenu={(e) => openMenu(e)}
              onMoveStart={closeMenu}
              onInit={(instance) => { flow.current = instance; }}
              fitView
              fitViewOptions={{ padding: 0.2, maxZoom: 1.2 }}
              colorMode="dark"
              proOptions={{ hideAttribution: true }}
            >
              <Background variant={BackgroundVariant.Dots} gap={22} size={1.3} color="hsl(var(--border-strong) / 0.85)" />
              <Controls showInteractive={false} position="bottom-left" orientation="horizontal" />
              <MiniMap className="max-md:!hidden" pannable zoomable nodeStrokeWidth={0} nodeBorderRadius={6}
                       nodeColor={(n) => `hsl(var(--node-${n.type ?? "agent"}) / 0.75)`} style={{ width: 160, height: 104 }} />
            </ReactFlow>
          )}
          {menu && (
            <CanvasMenu
              target={menu}
              onClose={closeMenu}
              onAdd={handleAddNode}
              onDuplicate={handleDuplicate}
              onDelete={handleDeleteNode}
              onFit={() => flow.current?.fitView({ padding: 0.2, duration: 300 })}
            />
          )}
          {!loading && nodes.length === 0 && (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
              <div className="flex max-w-xs animate-fade-up flex-col items-center gap-2 text-center">
                <span className="flex size-10 items-center justify-center rounded-xl bg-violet/10 text-accent-foreground ring-1 ring-inset ring-violet/25">
                  <MousePointerClick className="size-5" />
                </span>
                <p className="text-sm font-medium text-foreground">Start with an Input node</p>
                <p className="text-xs leading-relaxed text-subtle">
                  Drag nodes from the palette, or press <Kbd>1</Kbd>–<Kbd>5</Kbd>. A runnable workflow goes from an Input to an Output.
                </p>
              </div>
            </div>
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

      <Dialog open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} title="Keyboard shortcuts" description="Single-key shortcuts work when focus is not in a text field.">
        <dl className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2.5 text-sm">
          {SHORTCUTS.map(([combo, what]) => (
            <div key={what} className="contents">
              <dt className="flex items-center gap-1">
                {combo.map((c) => (c === "–" ? <span key={c} className="text-subtle">–</span> : <Kbd key={c}>{c === "mod" ? (/Mac/.test(navigator.platform) ? "⌘" : "Ctrl") : c}</Kbd>))}
              </dt>
              <dd className="text-muted-foreground">{what}</dd>
            </div>
          ))}
        </dl>
      </Dialog>
    </div>
  );
}
