import { AlertCircle, ArrowLeft, Ban, Loader2, RefreshCw, Repeat } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  cancelRun,
  getRun,
  getRunNodes,
  getRunReplays,
  getRunToolReceipts,
  replayRun,
} from "@/lib/api";
import { ACTIVE_STATUSES, executionSummary, explainRun, timestampMicros } from "@/lib/runTrace";
import type { NodeExecution, ToolReceipt, TraceEvent, WorkflowRun } from "@/types";

import { BudgetPanel } from "./BudgetPanel";
import { CheckpointsPanel } from "./CheckpointsPanel";
import { ReceiptsPanel } from "./ReceiptsPanel";
import { EvalSection } from "./EvalSection";
import { ExecutionSummaryCard } from "./ExecutionSummaryCard";
import { NodeDetailPanel } from "./NodeDetailPanel";
import { NodeLanes } from "./NodeLanes";
import { RunExplanation } from "./RunExplanation";
import { RunStatusBadge } from "./RunStatusBadge";
import { StreamStatus } from "./StreamStatus";
import { TraceEventDetail } from "./TraceEventDetail";
import { TraceTimeline } from "./TraceTimeline";
import { useRunTrace } from "./useRunTrace";

function MetricCard({ title, value }: { title: string; value: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <span className="text-lg font-semibold text-foreground">{value}</span>
      </CardHeader>
    </Card>
  );
}

function JsonBlock({ data }: { data: unknown }) {
  return (
    <pre className="max-h-64 overflow-auto rounded-md bg-background p-3 text-xs">
      {JSON.stringify(data ?? {}, null, 2)}
    </pre>
  );
}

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
  const [receipts, setReceipts] = useState<ToolReceipt[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [selected, setSelected] = useState<TraceEvent | null>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [replaying, setReplaying] = useState(false);
  const [cancelling, setCancelling] = useState(false);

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
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Button size="icon" variant="ghost" onClick={() => navigate("/runs")} title="Runs">
            <ArrowLeft className="h-4 w-4" />
          </Button>
          <div>
            <h1 className="font-mono text-sm text-muted-foreground">{run.id}</h1>
            <div className="mt-1 flex items-center gap-2">
              <span data-testid="run-status" data-status={run.status}>
                <RunStatusBadge status={run.status} />
              </span>
              <StreamStatus state={trace.stream} detail={trace.streamDetail} onRetry={trace.resume} />
              {run.replay_of_run_id && (
                <span className="text-xs text-muted-foreground">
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

      {/* Summary cards */}
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 lg:grid-cols-6">
        <MetricCard title="Status" value={<RunStatusBadge status={run.status} />} />
        <MetricCard
          title="Latency"
          value={run.total_latency_ms != null ? `${run.total_latency_ms} ms` : "—"}
        />
        <MetricCard title="Input tokens" value={run.total_input_tokens ?? "—"} />
        <MetricCard title="Output tokens" value={run.total_output_tokens ?? "—"} />
        <MetricCard
          title="Est. cost"
          value={
            run.estimated_cost_usd != null ? `$${run.estimated_cost_usd.toFixed(6)}` : "—"
          }
        />
        <MetricCard title="Started" value={<span className="text-xs">{fmtTime(run.started_at)}</span>} />
      </div>

      {run.cancel_requested_at && ACTIVE_STATUSES.has(run.status) && (
        <div className="rounded-md border border-border bg-secondary/40 px-3 py-2 text-sm text-muted-foreground">
          Cancellation requested at {fmtTime(run.cancel_requested_at)}. The worker stops at the next step
          boundary and aborts in-flight model calls; finished steps keep their results.
        </div>
      )}
      {(notice || trace.historyError || trace.historyCapped || trace.missing > 0) && (
        <div className="flex flex-col gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-500">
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

      <RunExplanation items={explanations} onSelectNode={selectNode} />

      <ExecutionSummaryCard summary={summary} />

      <BudgetPanel run={run} />

      <ReceiptsPanel run={run} receipts={receipts} onChanged={() => void refreshRun()} />

      <CheckpointsPanel run={run} nodes={nodes} />

      {/* Input / output / error */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Input</CardTitle>
          </CardHeader>
          <CardContent>
            <JsonBlock data={run.input} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>{run.status === "failed" ? "Error" : "Output"}</CardTitle>
          </CardHeader>
          <CardContent>
            {run.error_message ? (
              <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
                {run.error_message}
              </div>
            ) : (
              <JsonBlock data={run.output} />
            )}
          </CardContent>
        </Card>
      </div>

      {/* Evals */}
      <EvalSection runId={run.id} />

      {/* Node lanes + node detail */}
      <div className="flex flex-col gap-4 lg:flex-row">
        <div className="min-w-0 flex-1">
          <NodeLanes
            states={states}
            runStart={runStart}
            now={laneEnd}
            selected={selectedNode}
            onSelect={selectNode}
          />
        </div>
        {selectedNode && states[selectedNode] && (
          <NodeDetailPanel state={states[selectedNode]} onClose={() => setSelectedNode(null)} />
        )}
      </div>

      {/* Trace timeline + event detail */}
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
                      className="rounded-md border border-border px-2 py-1 text-xs hover:bg-secondary"
                    >
                      Compare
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
