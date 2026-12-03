/**
 * Client-side trace model (Phase 22): one ordered, de-duplicated view of a run
 * built from the stored trace (REST, paged) and the live stream (WebSocket),
 * plus the derived per-node state, execution summary, and "why" explanations.
 *
 * Everything here is pure and synchronous, so the run page and the builder share
 * it and it is unit tested without a browser.
 */
import { costKindOf, type CostKind } from "@/lib/format";
import type { TraceEvent, WorkflowRun } from "@/types";

type Meta = Record<string, unknown>;
const meta = (e: TraceEvent): Meta => (e.metadata_json ?? {}) as Meta;
const num = (v: unknown): number | undefined => (typeof v === "number" && Number.isFinite(v) ? v : undefined);

// --- ordering -------------------------------------------------------------------

const ISO = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$/;

/**
 * Microseconds since the epoch. The trace store and the live stream serialize
 * timestamps differently (zone suffix or not, 3 or 6 fractional digits), and
 * Date.parse drops microseconds, which decide the order of events emitted in
 * the same millisecond. A timestamp without a zone is UTC (the server's clock).
 */
export function timestampMicros(iso: string): number {
  const m = ISO.exec(iso);
  if (!m) {
    const t = Date.parse(iso);
    return Number.isFinite(t) ? t * 1000 : 0;
  }
  let zone = m[4] ?? "Z";
  if (/^[+-]\d{4}$/.test(zone)) zone = `${zone.slice(0, 3)}:${zone.slice(3)}`;
  const seconds = Date.parse(`${m[1]}T${m[2]}${zone}`);
  const micros = Number((m[3] ?? "").padEnd(6, "0").slice(0, 6));
  return seconds * 1000 + micros;
}

/** Same order as the server's trace API: timestamp, then per-emitter seq. */
function orderKey(e: TraceEvent): [number, number] {
  return [timestampMicros(e.timestamp), num(meta(e).seq) ?? 0];
}

function compareKeys(a: [number, number], b: [number, number]): number {
  return a[0] - b[0] || a[1] - b[1];
}

/**
 * An append-mostly, de-duplicated, ordered event log.
 *
 * Live events usually arrive in order, so `add` appends in O(batch). An event
 * that sorts before the tail (a history backfill, a late event from a
 * superseded worker) triggers one full re-sort. `events` is replaced, never
 * mutated, so React sees a new array exactly when something changed.
 */
export class TraceLog {
  events: TraceEvent[] = [];
  /** Whether the last `add` appended (true) or had to re-sort (false). */
  lastAddAppended = true;
  private ids = new Set<string>();
  private keys = new Map<string, [number, number]>();

  get size(): number {
    return this.events.length;
  }

  has(eventId: string): boolean {
    return this.ids.has(eventId);
  }

  /** Add events; returns the ones that were new (in the order given). */
  add(batch: readonly TraceEvent[]): TraceEvent[] {
    const fresh: TraceEvent[] = [];
    for (const e of batch) {
      if (!e || typeof e.event_id !== "string" || this.ids.has(e.event_id)) continue;
      this.ids.add(e.event_id);
      this.keys.set(e.event_id, orderKey(e));
      fresh.push(e);
    }
    if (fresh.length === 0) return fresh;
    const key = (e: TraceEvent) => this.keys.get(e.event_id)!;
    const sortedFresh = [...fresh].sort((a, b) => compareKeys(key(a), key(b)));
    const tail = this.events[this.events.length - 1];
    this.lastAddAppended = !tail || compareKeys(key(tail), key(sortedFresh[0])) <= 0;
    if (this.lastAddAppended) {
      this.events = this.events.concat(sortedFresh);
    } else {
      this.events = this.events.concat(sortedFresh).sort((a, b) => compareKeys(key(a), key(b)));
    }
    return fresh;
  }

  clear(): void {
    this.events = [];
    this.ids.clear();
    this.keys.clear();
  }
}

/**
 * Events known to be missing: each worker attempt (fencing token) numbers its
 * events 1, 2, 3, … so a hole in that sequence is an event this view never
 * received. Only meaningful for a complete history (not a truncated page).
 */
export function missingEventCount(events: readonly TraceEvent[]): number {
  const groups = new Map<string, { max: number; count: number }>();
  for (const e of events) {
    const m = meta(e);
    const seq = num(m.seq);
    if (seq === undefined) continue;
    const key = String(m.fencing_token ?? "");
    const g = groups.get(key) ?? { max: 0, count: 0 };
    g.max = Math.max(g.max, seq);
    g.count += 1;
    groups.set(key, g);
  }
  let missing = 0;
  for (const g of groups.values()) missing += Math.max(0, g.max - g.count);
  return missing;
}

// --- per-node state ---------------------------------------------------------------

export type NodePhase =
  | "running"
  | "completed"
  | "failed"
  | "skipped"
  | "reused"
  | "needs_reconciliation"
  | "cancelled";

export interface AgentStep {
  iteration: number;
  decision: string;
  tools: string[];
  forced: boolean;
}

export interface ToolCall {
  tool: string;
  status: "running" | "completed" | "failed" | "reused" | "rejected" | "needs_reconciliation";
  callIndex?: number;
  latencyMs?: number;
  error?: string;
}

/** What a media step did, taken from its own trace events. */
export interface MediaActivity {
  /** Files the step loaded (artifact_loaded), in order; "pdf" for a PDF document. */
  files: { id: string; name: string; kind: string }[];
  /** One line from the step's result event, e.g. "1/1 pages · ocr". */
  note?: string;
  /** The model or processor the capability filter chose for the step. */
  processor?: string;
  /** Set when the step moved off hosted models (resource_switched), e.g. "byok". */
  switchedTo?: string;
}

/** A short reading of a media result event; undefined for other events. */
export function mediaNote(e: TraceEvent): string | undefined {
  const m = meta(e);
  switch (e.event_type) {
    case "document_processed": {
      const methods = Object.keys((m.methods ?? {}) as Record<string, number>).join(" + ");
      return `${num(m.pages_read) ?? "?"}/${num(m.page_count) ?? "?"} pages${methods ? ` · ${methods}` : ""}`;
    }
    case "transcription_completed": {
      const secs = num(m.audio_seconds);
      const parts = [secs !== undefined ? `${secs.toFixed(1)} s` : "", `${num(m.segment_count) ?? 0} segments`,
                     typeof m.language === "string" ? m.language : "", m.cache_hit ? "cached" : ""];
      return parts.filter(Boolean).join(" · ");
    }
    case "retrieval_completed": {
      const top = num(m.top_score);
      return `${num(m.result_count) ?? 0} passages${top !== undefined ? ` · top ${top.toFixed(2)}` : ""}`;
    }
  }
  return undefined;
}

export interface NodeRunState {
  nodeId: string;
  phase: NodePhase;
  /** node_started events: >1 means the step was retried after an interruption. */
  starts: number;
  startedAt?: number; // µs, first start
  endedAt?: number; // µs, last finish
  latencyMs?: number;
  models: string[];
  modelCalls: number;
  inputTokens: number;
  outputTokens: number;
  costUsd: number;
  /** Where the cost came from: local inference is free, mock costs are simulated. */
  costKind: CostKind;
  costSources: string[];
  retries: number;
  lastRetryReason?: string;
  fallbackModel?: string;
  fallbackReason?: string;
  routing?: { policy: string; selected: string; reason: string };
  branch?: { selected: string[]; evaluations: Record<string, boolean>; defaultUsed: boolean };
  skipReason?: string;
  error?: string;
  agentSteps: AgentStep[];
  toolCalls: ToolCall[];
  /** Present once a media step has loaded a file or reported a result. */
  media?: MediaActivity;
}

export type NodeStates = Readonly<Record<string, NodeRunState>>;

function blank(nodeId: string): NodeRunState {
  return {
    nodeId, phase: "running", starts: 0, models: [], modelCalls: 0, inputTokens: 0, outputTokens: 0,
    costUsd: 0, costKind: "none", costSources: [], retries: 0, agentSteps: [], toolCalls: [],
  };
}

function copy(s: NodeRunState): NodeRunState {
  return {
    ...s, models: [...s.models], agentSteps: [...s.agentSteps], toolCalls: [...s.toolCalls],
    media: s.media ? { ...s.media, files: [...s.media.files] } : undefined,
  };
}

function finishTool(s: NodeRunState, e: TraceEvent, status: ToolCall["status"]): void {
  const m = meta(e);
  const callIndex = num(m.call_index);
  // The most recent unfinished call of this tool (and index, for agent calls).
  for (let i = s.toolCalls.length - 1; i >= 0; i--) {
    const c = s.toolCalls[i];
    if (c.tool === e.tool_name && c.status === "running" && (callIndex === undefined || c.callIndex === callIndex)) {
      s.toolCalls[i] = { ...c, status, latencyMs: e.latency_ms || undefined, error: e.error_message || undefined };
      return;
    }
  }
  s.toolCalls.push({ tool: e.tool_name, status, callIndex, latencyMs: e.latency_ms || undefined,
                     error: e.error_message || undefined });
}

/**
 * Fold events into per-node state. Returns a new record in which only the
 * nodes the batch touched are new objects, so a canvas can update just those.
 */
export function reduceNodeStates(prev: NodeStates, batch: readonly TraceEvent[]): NodeStates {
  const touched = new Map<string, NodeRunState>();
  const get = (id: string) => {
    let s = touched.get(id);
    if (!s) {
      s = prev[id] ? copy(prev[id]) : blank(id);
      touched.set(id, s);
    }
    return s;
  };
  for (const e of batch) {
    if (!e.node_id) continue;
    const s = get(e.node_id);
    const at = timestampMicros(e.timestamp);
    const m = meta(e);
    switch (e.event_type) {
      case "node_started":
        s.phase = "running";
        s.starts += 1;
        s.startedAt ??= at;
        s.error = undefined;
        break;
      case "node_completed":
        s.phase = "completed";
        s.endedAt = at;
        s.latencyMs = e.latency_ms || undefined;
        break;
      case "node_failed":
        // The engine fails the step after flagging reconciliation: keep the
        // more specific state, the run is paused, not failed.
        if (s.phase !== "needs_reconciliation") s.phase = /cancel/i.test(e.error_message) ? "cancelled" : "failed";
        s.endedAt = at;
        s.error = e.error_message || undefined;
        s.latencyMs = e.latency_ms || s.latencyMs;
        break;
      case "checkpoint_reused":
        s.phase = "reused";
        break;
      case "node_skipped":
        s.phase = "skipped";
        s.skipReason = typeof m.reason === "string" ? m.reason : "skipped";
        break;
      case "tool_reconciliation_required":
        s.phase = "needs_reconciliation";
        s.error = e.error_message || undefined;
        finishTool(s, e, "needs_reconciliation");
        break;
      case "model_completed":
        s.modelCalls += 1;
        if (e.model_name && !s.models.includes(e.model_name)) s.models.push(e.model_name);
        s.inputTokens += e.input_tokens;
        s.outputTokens += e.output_tokens;
        s.costUsd += e.estimated_cost_usd;
        if (typeof m.cost_source === "string" && !s.costSources.includes(m.cost_source)) {
          s.costSources.push(m.cost_source);
          s.costKind = costKindOf(s.costSources);
        }
        break;
      case "routing_decision":
        s.routing = {
          policy: String(m.policy ?? ""),
          selected: String(m.selected_model ?? e.model_name ?? ""),
          reason: String(m.reason ?? ""),
        };
        break;
      case "retry_scheduled":
        s.retries += 1;
        s.lastRetryReason = e.error_message || undefined;
        break;
      case "fallback_used":
        s.fallbackModel = String(m.fallback_model ?? e.model_name);
        s.fallbackReason = e.error_message || undefined;
        break;
      case "branch_selected":
        s.branch = {
          selected: Array.isArray(m.selected) ? (m.selected as unknown[]).map(String) : [],
          evaluations: (m.evaluations && typeof m.evaluations === "object" ? m.evaluations : {}) as Record<string, boolean>,
          defaultUsed: Boolean(m.default_used),
        };
        break;
      case "agent_step":
        s.agentSteps.push({
          iteration: num(m.iteration) ?? s.agentSteps.length + 1,
          decision: String(m.decision ?? ""),
          tools: Array.isArray(m.tools) ? (m.tools as unknown[]).map(String) : [],
          forced: Boolean(m.forced),
        });
        break;
      case "tool_called":
        s.toolCalls.push({ tool: e.tool_name, status: "running", callIndex: num(m.call_index) });
        break;
      case "tool_completed":
        finishTool(s, e, "completed");
        break;
      case "tool_failed":
        finishTool(s, e, "failed");
        break;
      case "tool_receipt_reused":
        finishTool(s, e, "reused");
        break;
      case "tool_request_rejected":
        s.toolCalls.push({ tool: e.tool_name, status: "rejected", callIndex: num(m.call_index),
                           error: e.error_message || undefined });
        break;
      case "artifact_loaded": {
        const id = String(m.artifact_id ?? "");
        s.media ??= { files: [] };
        // A step restarted after a crash loads the same file again: list it once.
        if (!s.media.files.some((f) => f.id === id)) {
          s.media.files.push({ id, name: String(m.filename ?? id), kind: m.kind === "document" ? "pdf" : String(m.kind ?? "text") });
        }
        break;
      }
      case "document_processed":
      case "transcription_completed":
      case "retrieval_completed":
        s.media ??= { files: [] };
        s.media.note = mediaNote(e);
        break;
      case "capability_filtered":
        // Agents emit this too; only media steps (which have loaded a file by now) keep it here.
        if (s.media && typeof m.selected_model === "string" && m.selected_model) s.media.processor = m.selected_model;
        break;
      case "resource_switched":
        s.media ??= { files: [] };
        s.media.switchedTo = String(m.selected_resource ?? "");
        break;
    }
  }
  if (touched.size === 0) return prev;
  return { ...prev, ...Object.fromEntries(touched) };
}

/**
 * Branch conditions in a stable order: matched first, then by id. The stored
 * trace (JSONB) does not keep the router's key order.
 */
export function branchEvaluations(branch: NonNullable<NodeRunState["branch"]>): [string, boolean][] {
  return Object.entries(branch.evaluations).sort(
    ([a, va], [b, vb]) => Number(vb) - Number(va) || a.localeCompare(b),
  );
}

// --- execution summary ------------------------------------------------------------

export interface ExecutionSummary {
  /** First to last event, or the run's recorded latency once finished. */
  wallMs: number | null;
  queueWaitMs: number | null;
  nodes: Record<NodePhase, number>;
  /** Most nodes executing at the same moment. */
  peakParallel: number;
  /** Total node busy time / wall time: >1 means branches overlapped. */
  parallelism: number | null;
  modelCalls: number;
  toolCalls: number;
  toolFailures: number;
  rejectedToolRequests: number;
  agentSteps: number;
  retries: number;
  fallbacks: number;
  recoveries: number;
  checkpointsReused: number;
  receiptsReused: number;
  inputTokens: number;
  outputTokens: number;
  costUsd: number;
  costKind: CostKind;
  byModel: { model: string; calls: number; tokens: number; costUsd: number }[];
  slowest: { nodeId: string; ms: number }[];
}

const isoMs = (iso: string | null | undefined) => (iso ? timestampMicros(iso) / 1000 : null);

export function executionSummary(
  run: WorkflowRun | null,
  events: readonly TraceEvent[],
  states: NodeStates,
): ExecutionSummary {
  const count = (t: string) => events.reduce((n, e) => n + (e.event_type === t ? 1 : 0), 0);
  const nodes: Record<NodePhase, number> = {
    running: 0, completed: 0, failed: 0, skipped: 0, reused: 0, needs_reconciliation: 0, cancelled: 0,
  };
  for (const s of Object.values(states)) if (s.starts > 0 || s.phase !== "running") nodes[s.phase] += 1;

  // Sweep node start/finish events for overlap.
  let active = 0;
  let peak = 0;
  const running = new Set<string>();
  for (const e of events) {
    if (e.event_type === "node_started") running.add(e.node_id);
    else if (e.event_type === "node_completed" || e.event_type === "node_failed") running.delete(e.node_id);
    else continue;
    active = running.size;
    peak = Math.max(peak, active);
  }

  const first = events[0] ? timestampMicros(events[0].timestamp) : null;
  const last = events.length ? timestampMicros(events[events.length - 1].timestamp) : null;
  const spanMs = first !== null && last !== null ? (last - first) / 1000 : null;
  const wallMs = run?.total_latency_ms ?? spanMs;
  let busyMs = 0;
  const slowest: { nodeId: string; ms: number }[] = [];
  for (const s of Object.values(states)) {
    const ms = s.latencyMs ?? (s.startedAt !== undefined && s.endedAt !== undefined ? (s.endedAt - s.startedAt) / 1000 : 0);
    if (ms > 0 && s.phase !== "reused") {
      busyMs += ms;
      slowest.push({ nodeId: s.nodeId, ms });
    }
  }
  slowest.sort((a, b) => b.ms - a.ms);

  const byModel = new Map<string, { model: string; calls: number; tokens: number; costUsd: number }>();
  let inputTokens = 0;
  let outputTokens = 0;
  let costUsd = 0;
  const sources: unknown[] = [];
  for (const e of events) {
    if (e.event_type !== "model_completed") continue;
    sources.push(e.metadata_json?.cost_source);
    inputTokens += e.input_tokens;
    outputTokens += e.output_tokens;
    costUsd += e.estimated_cost_usd;
    const row = byModel.get(e.model_name) ?? { model: e.model_name, calls: 0, tokens: 0, costUsd: 0 };
    row.calls += 1;
    row.tokens += e.input_tokens + e.output_tokens;
    row.costUsd += e.estimated_cost_usd;
    byModel.set(e.model_name, row);
  }

  const created = isoMs(run?.created_at);
  const started = isoMs(run?.started_at);
  return {
    wallMs,
    queueWaitMs: created !== null && started !== null ? Math.max(0, started - created) : null,
    nodes,
    peakParallel: peak,
    parallelism: wallMs && busyMs ? busyMs / wallMs : null,
    modelCalls: count("model_completed"),
    toolCalls: count("tool_called"),
    toolFailures: count("tool_failed"),
    rejectedToolRequests: count("tool_request_rejected"),
    agentSteps: count("agent_step"),
    retries: count("retry_scheduled"),
    fallbacks: count("fallback_used"),
    recoveries: count("run_recovered"),
    checkpointsReused: count("checkpoint_reused"),
    receiptsReused: count("tool_receipt_reused"),
    // The run record is authoritative once written (it includes reused checkpoints).
    inputTokens: run?.total_input_tokens ?? inputTokens,
    outputTokens: run?.total_output_tokens ?? outputTokens,
    costUsd: run?.estimated_cost_usd ?? costUsd,
    costKind: costKindOf(sources),
    byModel: [...byModel.values()].sort((a, b) => b.calls - a.calls),
    slowest: slowest.slice(0, 3),
  };
}

// --- explanations ------------------------------------------------------------------

export type ExplanationKind =
  | "failed"
  | "cancelled"
  | "recovered"
  | "budget"
  | "reconciliation"
  | "model"
  | "branch"
  | "retry"
  | "policy"
  | "tool"
  | "completed";

export interface Explanation {
  kind: ExplanationKind;
  tone: "error" | "warning" | "info" | "success";
  title: string;
  detail?: string;
  nodeId?: string;
  eventId?: string;
}

const money = (v: unknown) => (typeof v === "number" ? `$${v.toFixed(6)}` : "?");
const amount = (kind: string, v: unknown) => (kind === "cost" ? money(v) : typeof v === "number" ? `${v}` : "?");

const REASON_TEXT: Record<string, string> = {
  max_steps_exceeded: "It reached the run's step limit (max steps).",
  max_runtime_exceeded: "It ran longer than the run's runtime limit.",
  quota_exceeded: "A daily quota ran out (see Usage); it resets at 00:00 UTC.",
  validation_failed: "The workflow graph failed validation before any node ran.",
  agent_limit: "An agent hit one of its loop limits.",
  agent_policy_violation: "An agent broke its tool policy.",
  dead_lettered: "Workers kept stopping before it finished, so it was dead-lettered.",
};

/**
 * Why the run ended the way it did, then the decisions that shaped it. Built
 * only from recorded facts (run record + trace); nothing is inferred that the
 * trace does not state.
 */
export function explainRun(run: WorkflowRun | null, events: readonly TraceEvent[], states: NodeStates): Explanation[] {
  const out: Explanation[] = [];
  const find = (t: string) => events.find((e) => e.event_type === t);
  const findLast = (t: string) => {
    for (let i = events.length - 1; i >= 0; i--) if (events[i].event_type === t) return events[i];
    return undefined;
  };
  const status = run?.status ?? "";
  const reason = run?.termination_reason ?? "";

  // 1. Outcome.
  if (status === "failed" || status === "dead_lettered") {
    const exceeded = find("budget_exceeded");
    if (exceeded || reason === "budget_exceeded") {
      const m = exceeded ? meta(exceeded) : {};
      const kind = String(m.kind ?? "budget");
      out.push({
        kind: "budget", tone: "error", eventId: exceeded?.event_id, nodeId: exceeded?.node_id || undefined,
        title: `Stopped: the ${kind} budget was exceeded${exceeded?.node_id ? ` at node ${exceeded.node_id}` : ""}`,
        detail: exceeded
          ? `The next step needed ${amount(kind, m.requested)} but only ${amount(kind, m.available)} of the ${amount(kind, m.limit)} limit remained, so it was not started.`
          : run?.error_message ?? undefined,
      });
    } else {
      const failedNode = events.find((e) => e.event_type === "node_failed" && !/cancel/i.test(e.error_message));
      const s = failedNode ? states[failedNode.node_id] : undefined;
      const extras = [
        s?.retries ? `after ${s.retries} retr${s.retries === 1 ? "y" : "ies"}` : "",
        s?.fallbackModel ? `the fallback model ${s.fallbackModel} was also tried` : "",
      ].filter(Boolean).join("; ");
      out.push({
        kind: "failed", tone: "error", nodeId: failedNode?.node_id, eventId: failedNode?.event_id ?? findLast("run_failed")?.event_id,
        title: failedNode ? `Failed at node ${failedNode.node_id}` : "Failed",
        detail: [REASON_TEXT[reason], failedNode?.error_message || run?.error_message || findLast("run_failed")?.error_message,
                 extras && `(${extras})`].filter(Boolean).join(" "),
      });
    }
  } else if (status === "cancelled") {
    const ev = findLast("run_cancelled");
    const done = Object.values(states).filter((s) => s.phase === "completed" || s.phase === "reused").length;
    out.push({
      kind: "cancelled", tone: "warning", eventId: ev?.event_id,
      title: "Cancelled on request",
      detail: `${run?.cancel_requested_at ? `Requested at ${new Date(run.cancel_requested_at).toLocaleTimeString()}. ` : ""}`
        + "The worker stops at the next step boundary and aborts in-flight model calls; "
        + `${done} node${done === 1 ? "" : "s"} finished before it stopped.`,
    });
  } else if (status === "needs_reconciliation") {
    const pending = events.filter((e) => e.event_type === "tool_reconciliation_required");
    out.push({
      kind: "reconciliation", tone: "warning", eventId: findLast("run_needs_reconciliation")?.event_id,
      title: "Paused: a tool call needs reconciliation",
      detail: "A side-effecting tool may have run, but its result was not recorded (the worker stopped mid-call). "
        + "Running it again could repeat the effect, so the run waits. Check the external system, record the outcome "
        + "under Tool receipts, then resume.",
    });
    for (const e of pending) {
      out.push({
        kind: "reconciliation", tone: "warning", nodeId: e.node_id, eventId: e.event_id,
        title: `${e.tool_name || "tool"} at node ${e.node_id}`,
        detail: [e.error_message, typeof meta(e).receipt_id === "string" ? `receipt ${meta(e).receipt_id}` : ""]
          .filter(Boolean).join(" · "),
      });
    }
  } else if (status === "completed") {
    const n = Object.values(states).filter((s) => s.phase === "completed" || s.phase === "reused").length;
    out.push({
      kind: "completed", tone: "success", eventId: findLast("run_completed")?.event_id,
      title: "Completed",
      detail: `${n} node${n === 1 ? "" : "s"} finished${run?.total_latency_ms != null ? ` in ${run.total_latency_ms} ms` : ""}.`,
    });
  }

  // 2. Recovery.
  for (const e of events.filter((x) => x.event_type === "run_recovered")) {
    const m = meta(e);
    const reused = Array.isArray(m.completed_checkpoints) ? (m.completed_checkpoints as unknown[]).map(String) : [];
    out.push({
      kind: "recovered", tone: "info", eventId: e.event_id,
      title: `Recovered on attempt ${num(m.attempt) ?? "?"}`,
      detail: "The previous worker stopped before finishing (its lease expired), so another worker took over. "
        + (reused.length
          ? `It reused ${reused.length} completed checkpoint${reused.length === 1 ? "" : "s"} (${reused.join(", ")}) instead of running them again.`
          : "No step had completed yet, so it started from the beginning."),
    });
  }
  if (status !== "failed" && find("budget_warning")) {
    const b = (meta(find("budget_warning")!).budget ?? {}) as Meta;
    out.push({
      kind: "budget", tone: "warning", eventId: find("budget_warning")!.event_id,
      title: "Budget warning",
      detail: `Consumption crossed the warning threshold: ${money(b.consumed_usd)} of ${b.limit_usd == null ? "no" : money(b.limit_usd)} cost limit, `
        + `${b.consumed_tokens ?? "?"} of ${b.limit_tokens ?? "no"} token limit.`,
    });
  }

  // 3. Decisions: model selection, branches, retries, policy.
  for (const s of Object.values(states)) {
    if (s.routing) {
      out.push({
        kind: "model", tone: "info", nodeId: s.nodeId,
        title: `${s.nodeId}: ${s.routing.selected} chosen by the ${s.routing.policy || "routing"} policy`,
        detail: s.routing.reason || undefined,
      });
    }
    if (s.fallbackModel) {
      out.push({
        kind: "model", tone: "warning", nodeId: s.nodeId,
        title: `${s.nodeId}: fell back to ${s.fallbackModel}`,
        detail: s.fallbackReason ? `The primary model failed: ${s.fallbackReason}` : undefined,
      });
    }
    if (s.branch) {
      const evals = branchEvaluations(s.branch).map(([k, v]) => `${k} ${v ? "matched" : "did not match"}`);
      out.push({
        kind: "branch", tone: "info", nodeId: s.nodeId,
        title: `${s.nodeId}: took ${s.branch.selected.join(", ") || "no branch"}${s.branch.defaultUsed ? " (default)" : ""}`,
        detail: evals.length ? `Conditions: ${evals.join("; ")}.` : undefined,
      });
    }
    if (s.retries > 0 && s.phase !== "failed") {
      out.push({
        kind: "retry", tone: "info", nodeId: s.nodeId,
        title: `${s.nodeId}: retried ${s.retries} time${s.retries === 1 ? "" : "s"}`,
        detail: s.lastRetryReason,
      });
    }
    // Why a tool was invoked: the agent's own decision, within its allowlist.
    const asked = s.agentSteps.filter((st) => st.tools.length > 0);
    if (asked.length) {
      const tools = [...new Set(asked.flatMap((st) => st.tools))];
      const reused = s.toolCalls.filter((c) => c.status === "reused").length;
      out.push({
        kind: "tool", tone: "info", nodeId: s.nodeId,
        title: `${s.nodeId}: the model asked for ${tools.join(", ")} in ${asked.length} step${asked.length === 1 ? "" : "s"}`,
        detail: `Each request was checked against the node's tool allowlist and the tool's input schema before it ran`
          + (asked.some((st) => st.forced) ? "; the final step was forced to answer after the step limit" : "")
          + (reused ? `; ${reused} call${reused === 1 ? " was" : "s were"} answered from a stored receipt instead of running again.` : "."),
      });
    }
    const rejected = s.toolCalls.filter((c) => c.status === "rejected");
    if (rejected.length) {
      out.push({
        kind: "policy", tone: "warning", nodeId: s.nodeId,
        title: `${s.nodeId}: rejected ${rejected.length} tool request${rejected.length === 1 ? "" : "s"}`,
        detail: rejected.map((c) => `${c.tool}: ${c.error ?? "not allowed"}`).join("; "),
      });
    }
  }
  const skipped = Object.values(states).filter((s) => s.phase === "skipped");
  if (skipped.length) {
    out.push({
      kind: "branch", tone: "info",
      title: `Skipped ${skipped.length} node${skipped.length === 1 ? "" : "s"}: ${skipped.map((s) => s.nodeId).join(", ")}`,
      detail: [...new Set(skipped.map((s) => s.skipReason ?? "skipped"))].join("; "),
    });
  }
  return out;
}

/** Run statuses after which no more events will arrive without a user action. */
export const FINAL_STATUSES = new Set(["completed", "failed", "cancelled", "dead_lettered"]);
export const ACTIVE_STATUSES = new Set(["queued", "running"]);
