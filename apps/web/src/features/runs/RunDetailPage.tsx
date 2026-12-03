import { JsonView } from "@/components/ui/json";
import { AlertCircle, ArrowLeft, Ban, GitCompare, Loader2, RefreshCw, Repeat, Workflow } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Stat } from "@/components/ui/states";
import {
  ApiError,
  cancelRun,
  getRun,
  getRunNodes,
  getWorkflow,
  getRunReplays,
  getRunToolReceipts,
  replayRun,
} from "@/lib/api";
import { ACTIVE_STATUSES, executionSummary, explainRun, FINAL_STATUSES, timestampMicros } from "@/lib/runTrace";
import type { NodeExecution, ToolReceipt, TraceEvent, WorkflowRun } from "@/types";

import { BudgetPanel } from "./BudgetPanel";
import { CallsPanel } from "./CallsPanel";
import { CheckpointsPanel } from "./CheckpointsPanel";
import { QuotaStop } from "./QuotaStop";
import { RunFilesCard } from "./RunFiles";
import { ReceiptsPanel } from "./ReceiptsPanel";
import { EvalSection } from "./EvalSection";
import { ExecutionSummaryCard } from "./ExecutionSummaryCard";
import { NodeDetailPanel } from "./NodeDetailPanel";
import { NodeLanes } from "./NodeLanes";
import { RecoveryTimeline } from "./RecoveryTimeline";
import { RunGraph } from "./RunGraph";
import { RunExplanation } from "./RunExplanation";
import { RunStatusBadge } from "./RunStatusBadge";
import { StreamStatus } from "./StreamStatus";
import { TraceEventDetail } from "./TraceEventDetail";
import { TraceTimeline } from "./TraceTimeline";
import { useRunTrace } from "./useRunTrace";
import { formatCost } from "@/lib/format";

const JsonBlock = JsonView;

/** Debugger sections, in page order; the nav scrolls to them and tracks the one in view. */
const SECTIONS = [
  ["story", "Story"],
  ["graph", "Graph"],
  ["timeline", "Timeline"],
  ["calls", "Models & tools"],
  ["budget", "Budget"],
  ["recovery", "Recovery"],
  ["io", "Input & output"],
  ["evals", "Evals"],
] as const;

function Section({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  return (
    <section id={`run-${id}`} aria-label={title} className="flex scroll-mt-28 flex-col gap-3">
      <h2 className="index-label"><b>{title}</b></h2>
      {children}
    </section>
  );
}

function useActiveSection(ids: readonly string[]): string {
  const [active, setActive] = useState(ids[0]);
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const inBand = new Set<string>();
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) inBand.add(e.target.id);
          else inBand.delete(e.target.id);
        }
        const topmost = ids.find((id) => inBand.has(`run-${id}`));
        if (topmost) {
          setActive(topmost);
          return;
        }
        // Nothing in the band. After a jump to the top (Home, a link) the first
        // section sits below it, so the last section passed would stay lit.
        const first = document.getElementById(`run-${ids[0]}`);
        if (first && first.getBoundingClientRect().top > 0) setActive(ids[0]);
      },
      { rootMargin: "-20% 0px -65% 0px" },
    );
    ids.forEach((id) => {
      const el = document.getElementById(`run-${id}`);
      if (el) io.observe(el);
    });
    return () => io.disconnect();
  }, [ids]);
  return active;
}

const fmtDuration = (ms: number | null | undefined) =>
  ms == null ? "—" : ms >= 60_000 ? `${(ms / 60_000).toFixed(1)} min` : ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms} ms`;
const fmtInt = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString());

/** While a run is live, re-read the run record (status, budget) this often. */
const RUN_REFRESH_MS = 4000;
const LIVE_DERIVE_MS = 500;

/** `value`, updated at most every `ms`; passed through when ms is 0. `value` must be stable (memoized). */
function useThrottled<T>(value: T, ms: number): T {
  const [shown, setShown] = useState(value);
  const last = useRef(0);
  useEffect(() => {
    if (ms <= 0) return;
    const apply = () => {
      last.current = Date.now();
      setShown(value);
    };
    const wait = last.current + ms - Date.now();
    if (wait <= 0) {
      apply();
      return;
    }
    const t = setTimeout(apply, wait);
    return () => clearTimeout(t);
  }, [value, ms]);
  return ms <= 0 ? value : shown;
}

const fmtTime = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : "—");

export function RunDetailPage() {
  const { runId } = useParams<{ runId: string }>();
  const navigate = useNavigate();

  const [run, setRun] = useState<WorkflowRun | null>(null);
  const [replays, setReplays] = useState<WorkflowRun[]>([]);
  const [nodes, setNodes] = useState<NodeExecution[]>([]);
  const nodeTypes = useMemo(() => new Map(nodes.map((n) => [n.node_id, n.node_type])), [nodes]);
  const [receipts, setReceipts] = useState<ToolReceipt[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [selected, setSelected] = useState<TraceEvent | null>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [replaying, setReplaying] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [workflowName, setWorkflowName] = useState<string | null>(null);
  const workflowId = run?.workflow_id;
  useEffect(() => {
    if (!workflowId) return;
    let live = true;
    getWorkflow(workflowId)
      .then((w) => live && setWorkflowName(w.name))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [workflowId]);

  /** Run record, checkpoints, receipts: cheap, re-read while live. */
  const refreshRun = useCallback(async () => {
    if (!runId) return;
    try {
      const [runData, nodeData, receiptData] = await Promise.all([
        getRun(runId),
        getRunNodes(runId).catch(() => null),
        getRunToolReceipts(runId).catch(() => null),
      ]);
      setRun(runData);
      if (nodeData) setNodes(nodeData);
      if (receiptData) setReceipts(receiptData);
      setNotice(null);
    } catch (err) {
      // Keep showing what we have; say that it may be stale.
      setNotice(err instanceof ApiError && err.status === 0 ? err.message : "Could not refresh the run.");
    }
  }, [runId]);

  const load = useCallback(async () => {
    if (!runId) return;
    setLoading(true);
    setError(null);
    setNotFound(false);
    try {
      const [runData, replayData, nodeData, receiptData] = await Promise.all([
        getRun(runId),
        getRunReplays(runId).catch(() => [] as WorkflowRun[]),
        getRunNodes(runId).catch(() => [] as NodeExecution[]),
        getRunToolReceipts(runId).catch(() => [] as ToolReceipt[]),
      ]);
      setRun(runData);
      setReplays(replayData);
      setNodes(nodeData);
      setReceipts(receiptData);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
      } else {
        setError(err instanceof ApiError ? err.message : "Failed to load run.");
      }
    } finally {
      setLoading(false);
    }
  }, [runId]);

  const live = run != null && ACTIVE_STATUSES.has(run.status);
  const trace = useRunTrace(runId ?? null, {
    live,
    final: run != null && FINAL_STATUSES.has(run.status),
    // Finished, paused, or gave up: the run record has the final word.
    onStreamStopped: () => void refreshRun(),
  });
  const { events, states } = trace;

  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => void refreshRun(), RUN_REFRESH_MS);
    return () => clearInterval(t);
  }, [live, refreshRun]);

  // O(events) each: while live, recompute at most every LIVE_DERIVE_MS (a
  // 100k-event trace costs ~10 ms per pass; see docs/performance.md).
  const traceSnapshot = useMemo(() => ({ events, states }), [events, states]);
  const derived = useThrottled(traceSnapshot, live ? LIVE_DERIVE_MS : 0);
  const summary = useMemo(() => executionSummary(run, derived.events, derived.states), [run, derived]);
  const explanations = useMemo(() => explainRun(run, derived.events, derived.states), [run, derived]);
  const runStart = events.length
    ? timestampMicros(events[0].timestamp)
    : run?.started_at
      ? timestampMicros(run.started_at)
      : null;
  const laneEnd = live ? Date.now() * 1000 : events.length ? timestampMicros(events[events.length - 1].timestamp) : 0;
  const selectNode = useCallback((id: string) => {
    setSelectedNode((cur) => (cur === id ? null : id));
    setSelected(null);
  }, []);

  const sectionIds = useMemo(() => SECTIONS.map(([id]) => id), []);
  const activeSection = useActiveSection(loading ? [] : sectionIds);

  const handleReplay = useCallback(async () => {
    if (!runId) return;
    setReplaying(true);
    try {
      const replay = await replayRun(runId);
      navigate(`/runs/${replay.id}`);
    } catch {
      setError("Failed to start replay.");
    } finally {
      setReplaying(false);
    }
  }, [runId, navigate]);

  const handleCancel = useCallback(async () => {
    if (!runId) return;
    setCancelling(true);
    try {
      setRun(await cancelRun(runId));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to cancel run.");
    } finally {
      setCancelling(false);
    }
  }, [runId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading run…
      </div>
    );
  }

  if (notFound) {
    return (
      <div className="mx-auto flex max-w-3xl flex-col gap-4">
        <Button variant="ghost" className="w-fit" onClick={() => navigate("/runs")}>
          <ArrowLeft className="h-4 w-4" /> Runs
        </Button>
        <Card>
          <CardHeader>
            <CardTitle>Run not found</CardTitle>
          </CardHeader>
          <CardContent className="text-sm text-muted-foreground">
            No run exists with id <code>{runId}</code>.
          </CardContent>
        </Card>
      </div>
    );
  }

  if (error || !run) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
        <AlertCircle className="h-4 w-4" />
        {error ?? "Failed to load run."}
        <Button size="sm" variant="outline" className="ml-3" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-7xl flex-col gap-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex min-w-0 items-start gap-3">
          <Button size="icon" variant="ghost" onClick={() => navigate("/runs")} aria-label="Runs" title="Runs">
            <ArrowLeft className="h-4 w-4" />
          </Button>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="min-w-0 truncate text-[1.45rem] font-semibold leading-tight tracking-[-0.025em]">
                {workflowName ?? "Run"}
                <span className="ml-2 font-mono text-sm font-normal text-subtle">run {run.id.slice(0, 8)}</span>
              </h1>
              <span data-testid="run-status" data-status={run.status}>
                <RunStatusBadge status={run.status} />
              </span>
              <StreamStatus state={trace.stream} detail={trace.streamDetail} onRetry={trace.resume} />
            </div>
            <p className="mt-1 truncate font-mono text-xs text-subtle">{run.id}</p>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
              <Link to={`/workflows/${run.workflow_id}/builder`} className="inline-flex items-center gap-1 hover:text-foreground">
                <Workflow className="size-3" /> open workflow
              </Link>
              <span>started {fmtTime(run.started_at)}</span>
              {run.replay_of_run_id && (
                <span>
                  replay of{" "}
                  <Link
                    to={`/runs/${run.replay_of_run_id}`}
                    className="font-mono underline hover:text-foreground"
                  >
                    {run.replay_of_run_id.slice(0, 8)}…
                  </Link>
                  {" · "}
                  <Link
                    to={`/runs/${run.replay_of_run_id}/diff/${run.id}`}
                    className="underline hover:text-foreground"
                  >
                    compare with original
                  </Link>
                </span>
              )}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {["queued", "running", "needs_reconciliation"].includes(run.status) && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => void handleCancel()}
              disabled={cancelling || run.cancel_requested_at != null}
              title="Queued runs stop at once; running runs stop at the next step boundary"
            >
              {cancelling ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Ban className="h-3.5 w-3.5" />
              )}
              {run.cancel_requested_at ? "Cancelling…" : "Cancel"}
            </Button>
          )}
          <Button size="sm" onClick={() => void handleReplay()} disabled={replaying}>
            {replaying ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Repeat className="h-3.5 w-3.5" />
            )}
            Replay run
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              void refreshRun();
              trace.reloadHistory();
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
        </div>
      </div>

      {/* Key numbers */}
      <Card className="grid grid-cols-2 overflow-hidden sm:grid-cols-4 lg:grid-cols-7 [&>div]:border-b [&>div]:border-r [&>div]:border-border [&>div]:p-4 lg:[&>div]:border-b-0 lg:[&>div:last-child]:border-r-0">
        <Stat label="Duration" value={fmtDuration(run.total_latency_ms)} />
        <Stat label="Tokens" value={fmtInt((run.total_input_tokens ?? 0) + (run.total_output_tokens ?? 0))}
              hint={`${fmtInt(run.total_input_tokens)} in · ${fmtInt(run.total_output_tokens)} out`} />
        <Stat label="Cost" value={summary.costKind === "local" && !run.estimated_cost_usd ? "Free" : formatCost(run.estimated_cost_usd, summary.costKind)}
              hint={summary.costKind === "local" ? "local inference, no API charge" : summary.costKind === "simulated" ? "mock provider" : run.estimated_cost_usd != null ? "estimated" : undefined} />
        <Stat label="Model calls" value={fmtInt(summary.modelCalls)} hint={summary.byModel.map((m) => m.model).slice(0, 2).join(", ") || undefined} />
        <Stat label="Tool calls" value={fmtInt(summary.toolCalls)} hint={summary.receiptsReused ? `${summary.receiptsReused} from receipts` : undefined} />
        <Stat label="Retries" value={fmtInt(summary.retries)} tone={summary.retries > 0 ? "warning" : "default"}
              hint={summary.fallbacks ? `${summary.fallbacks} fallback${summary.fallbacks === 1 ? "" : "s"}` : undefined} />
        <Stat label="Attempts" value={fmtInt(run.attempt_count ?? 1)} tone={run.recovered ? "violet" : "default"}
              hint={run.recovered ? "recovered after worker loss" : undefined} />
      </Card>

      {run.cancel_requested_at && ACTIVE_STATUSES.has(run.status) && (
        <div className="rounded-md border border-border bg-secondary/40 px-3 py-2 text-sm text-muted-foreground">
          Cancellation requested at {fmtTime(run.cancel_requested_at)}. The worker stops at the next step
          boundary and aborts in-flight model calls; finished steps keep their results.
        </div>
      )}
      {(notice || trace.historyError || trace.historyCapped || trace.missing > 0) && (
        <div className="flex flex-col gap-1 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          {notice && <span>{notice} Showing the last known state.</span>}
          {trace.historyError && (
            <span>
              Stored trace could not be loaded ({trace.historyError}).{" "}
              <button className="underline" onClick={trace.reloadHistory}>
                Retry
              </button>
            </span>
          )}
          {trace.historyCapped && (
            <span>
              This trace has {trace.historyTotal} events; the first {events.length} are loaded.
            </span>
          )}
          {trace.missing > 0 && (
            <span>
              {trace.missing} event{trace.missing === 1 ? " is" : "s are"} missing from this view (sequence gaps
              {live ? "; they are loaded from the trace store when the run stops" : " in the stored trace"}).
            </span>
          )}
        </div>
      )}

      {/* Section navigation */}
      <nav aria-label="Run sections" className="sticky -top-4 z-20 -mx-1 overflow-x-auto border-b border-border bg-background/80 px-1 backdrop-blur-xl md:-top-6 lg:-top-8">
        <ul className="flex min-w-max gap-1 py-2">
          {SECTIONS.map(([id, label]) => (
            <li key={id}>
              <a
                href={`#run-${id}`}
                onClick={(e) => {
                  e.preventDefault();
                  document.getElementById(`run-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
                }}
                aria-current={activeSection === id ? "true" : undefined}
                className={
                  "rounded-md px-2.5 py-1 text-xs transition-colors duration-fast " +
                  (activeSection === id ? "bg-white/[0.08] font-medium text-foreground shadow-e1" : "text-muted-foreground hover:text-foreground")
                }
              >
                {label}
              </a>
            </li>
          ))}
        </ul>
      </nav>

      <Section id="story" title="Story">
        <RunExplanation items={explanations} onSelectNode={selectNode} />
        {run.termination_reason === "quota_exceeded" && <QuotaStop />}
        <ExecutionSummaryCard summary={summary} />
        <RunFilesCard run={run} states={states} nodeTypes={nodeTypes} onSelectNode={selectNode} />
      </Section>

      <Section id="graph" title="Execution graph">
        <div className="flex flex-col gap-4 lg:flex-row">
          <div className="flex min-w-0 flex-1 flex-col gap-4">
            <RunGraph run={run} states={states} selected={selectedNode} onSelect={selectNode} />
            <NodeLanes
              states={states}
              events={derived.events}
              nodeTypes={nodeTypes}
              onSelectEvent={setSelected}
              runStart={runStart}
              now={laneEnd}
              selected={selectedNode}
              onSelect={selectNode}
            />
          </div>
          {selectedNode && states[selectedNode] && (
            <NodeDetailPanel
              state={states[selectedNode]}
              onClose={() => setSelectedNode(null)}
              output={nodes.find((n) => n.node_id === selectedNode && n.status === "completed")?.output}
            />
          )}
        </div>
      </Section>

      <Section id="timeline" title="Event timeline">
        <div className="flex flex-col gap-4 lg:flex-row">
          <TraceTimeline
            events={events}
            live={live}
            nodeFilter={selectedNode}
            onClearNodeFilter={() => setSelectedNode(null)}
            selected={selected}
            onSelect={setSelected}
            header={
              trace.historyLoading ? (
                <span className="flex items-center gap-1 text-xs text-muted-foreground">
                  <Loader2 className="h-3 w-3 animate-spin" /> loading stored trace
                  {trace.historyTotal ? ` (${events.length} of ${trace.historyTotal})` : "…"}
                </span>
              ) : undefined
            }
          />

          {selected && <TraceEventDetail event={selected} onClose={() => setSelected(null)} />}
        </div>
      </Section>

      <Section id="calls" title="Models and tools">
        <CallsPanel events={derived.events} states={derived.states} runStart={runStart} onSelectEvent={setSelected} />
      </Section>

      <Section id="budget" title="Budget">
        <BudgetPanel run={run} />
      </Section>

      <Section id="recovery" title="Recovery and side effects">
        <RecoveryTimeline events={derived.events} runStart={runStart} onSelectEvent={setSelected} />
        <ReceiptsPanel run={run} receipts={receipts} onChanged={() => void refreshRun()} />
        <CheckpointsPanel run={run} nodes={nodes} />
      </Section>

      <Section id="io" title="Input and output">
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>Input</CardTitle>
            </CardHeader>
            <CardContent>
              <JsonBlock data={run.input} />
            </CardContent>
          </Card>
          <Card className={run.error_message ? "border-destructive/40" : undefined}>
            <CardHeader>
              <CardTitle>{run.status === "failed" ? "Error" : "Output"}</CardTitle>
            </CardHeader>
            <CardContent>
              {run.error_message ? (
                <div className="flex flex-col gap-2">
                  <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
                    {run.error_message}
                  </div>
                  {explanations[0] && explanations[0].tone === "error" && explanations[0].nodeId && (
                    <button type="button" className="w-fit text-xs text-muted-foreground underline hover:text-foreground" onClick={() => {
                      selectNode(explanations[0].nodeId!);
                      document.getElementById("run-graph")?.scrollIntoView({ behavior: "smooth" });
                    }}>
                      Inspect the failing step
                    </button>
                  )}
                </div>
              ) : (
                <JsonBlock data={run.output} />
              )}
            </CardContent>
          </Card>
        </div>
      </Section>

      <Section id="evals" title="Evaluation">
        <EvalSection runId={run.id} />
      </Section>

      {/* Replays of this run */}
      {replays.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Replays ({replays.length})</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-2">
              {replays.map((r) => (
                <li
                  key={r.id}
                  className="flex items-center justify-between rounded-md border border-border px-3 py-2 text-sm"
                >
                  <Link to={`/runs/${r.id}`} className="truncate font-mono text-xs hover:underline">
                    {r.id}
                  </Link>
                  <span className="flex items-center gap-3">
                    <span className="text-xs text-muted-foreground">
                      {new Date(r.created_at).toLocaleString()}
                    </span>
                    <RunStatusBadge status={r.status} />
                    <Link
                      to={`/runs/${run.id}/diff/${r.id}`}
                      className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs hover:bg-secondary"
                    >
                      <GitCompare className="size-3" /> Compare
                    </Link>
                  </span>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
