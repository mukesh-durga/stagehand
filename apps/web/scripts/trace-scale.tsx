/**
 * Frontend trace-scale audit (Phase 22).
 *
 *   npx vite-node scripts/trace-scale.tsx [--out benchmarks/results/trace_scale.json]
 *
 * Synthetic traces (500 nodes, parallel waves of 25, agent tool calls) at 20k
 * and 100k events. Measures, in Node on this machine (not a browser):
 *
 * - trace model: bulk load, live arrival in frames, summary/explanations;
 * - builder canvas updates: the old per-event node map vs the new per-frame
 *   applyNodeStates (pure JS cost, and the number of React state updates);
 * - run page rendering: the old "show all" timeline vs the new paged one, and
 *   the node lanes (react-dom/server renderToString: markup cost and size,
 *   not layout/paint), and pairing model and tool calls into spans.
 *
 * Browser layout, paint, and React Flow's own rendering are not measured here.
 */
import { writeFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { performance } from "node:perf_hooks";

import { renderToString } from "react-dom/server";

import { applyNodeStates } from "@/features/builder/liveRun";
import type { BuilderNode } from "@/features/builder/graph";
import { NodeLanes } from "@/features/runs/NodeLanes";
import { buildCallSpans } from "@/lib/spans";
import { TraceTimeline } from "@/features/runs/TraceTimeline";
import {
  TraceLog,
  executionSummary,
  explainRun,
  missingEventCount,
  reduceNodeStates,
  timestampMicros,
  type NodeStates,
} from "@/lib/runTrace";
import { agentSummary } from "@/lib/traceSummary";
import type { TraceEvent } from "@/types";

const NODES = 500;
const WAVE = 25; // nodes running in parallel
const FRAME = 50; // live events per animation frame (≈3 000 events/s at 60 fps)
const REPS = 5;

function synthTrace(targetEvents: number): TraceEvent[] {
  const events: TraceEvent[] = [];
  const toolsPerNode = Math.max(0, Math.round((targetEvents / NODES - 6) / 2));
  let seq = 0;
  let t = Date.parse("2026-12-02T10:00:00Z") * 1000; // µs
  const push = (type: string, node_id: string, extra: Partial<TraceEvent> = {}, meta: Record<string, unknown> = {}) => {
    seq += 1;
    t += 37;
    const ms = Math.floor(t / 1000);
    const iso = new Date(ms).toISOString().replace("Z", `${String(t % 1000).padStart(3, "0")}Z`);
    events.push({
      event_id: `ev-${seq}`, run_id: "r", workflow_id: "w", workflow_version_id: "v", node_id, event_type: type,
      status: "running", timestamp: iso, latency_ms: 0, model_name: "", input_tokens: 0, output_tokens: 0,
      estimated_cost_usd: 0, tool_name: "", retry_count: 0, error_message: "",
      metadata_json: { seq, fencing_token: 1, ...meta }, ...extra,
    });
  };
  push("run_started", "");
  for (let w = 0; w < NODES; w += WAVE) {
    const wave = Array.from({ length: WAVE }, (_, i) => `node-${w + i}`);
    wave.forEach((id) => push("node_started", id));
    wave.forEach((id) => push("model_called", id, { model_name: "m" }));
    for (let k = 0; k < toolsPerNode; k++) {
      wave.forEach((id) => push("tool_called", id, { tool_name: "calculator" }, { call_index: k, agent_call: true }));
      wave.forEach((id) => push("tool_completed", id, { tool_name: "calculator", latency_ms: 2 }, { call_index: k }));
    }
    wave.forEach((id) => push("model_completed", id, { model_name: "m", input_tokens: 50, output_tokens: 20, estimated_cost_usd: 0.0001 }));
    wave.forEach((id) => push("agent_step", id, {}, { iteration: 1, decision: "final" }));
    wave.forEach((id) => push("node_completed", id, { latency_ms: 40 }));
  }
  push("run_completed", "");
  return events;
}

function median(xs: number[]): number {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
}

function time<T>(fn: () => T): [number, T] {
  const t0 = performance.now();
  const out = fn();
  return [performance.now() - t0, out];
}

function rep(fn: () => number): number {
  return Number(median(Array.from({ length: REPS }, fn)).toFixed(2));
}

/** The pre-Phase-22 run page: "Show all N events" rendered every row. */
function LegacyAllRows({ events }: { events: TraceEvent[] }) {
  return (
    <ul className="flex flex-col gap-1 font-mono text-xs">
      {events.map((e) => (
        <li key={e.event_id}>
          <button className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left hover:bg-secondary">
            <span className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium">{e.event_type}</span>
            {e.node_id && <span className="text-muted-foreground">{e.node_id}</span>}
            {e.model_name && <span className="text-violet-400">{e.model_name}</span>}
            {e.tool_name && <span className="text-amber-400">{e.tool_name}</span>}
            {agentSummary(e) && <span className="text-sky-400">{agentSummary(e)}</span>}
            {e.latency_ms > 0 && <span className="text-muted-foreground">{e.latency_ms}ms</span>}
            <span className="ml-auto shrink-0 text-muted-foreground">{new Date(e.timestamp).toLocaleTimeString()}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function scenario(target: number) {
  const events = synthTrace(target);
  const nodes: BuilderNode[] = Array.from({ length: NODES }, (_, i) => ({
    id: `node-${i}`, type: "agent", position: { x: 0, y: 0 }, data: { config: {} },
  }) as BuilderNode);

  // --- trace model ---
  const bulkMs = rep(() => time(() => {
    const log = new TraceLog();
    log.add(events);
    reduceNodeStates({}, log.events);
  })[0]);

  const frameTimes: number[] = [];
  const liveTotal = rep(() => {
    frameTimes.length = 0;
    const log = new TraceLog();
    let states: NodeStates = {};
    const t0 = performance.now();
    for (let i = 0; i < events.length; i += FRAME) {
      const f0 = performance.now();
      const fresh = log.add(events.slice(i, i + FRAME));
      states = reduceNodeStates(states, fresh);
      frameTimes.push(performance.now() - f0);
    }
    return performance.now() - t0;
  });
  const sortedFrames = [...frameTimes].sort((a, b) => a - b);
  const p99Frame = Number(sortedFrames[Math.floor(sortedFrames.length * 0.99)].toFixed(3));

  const log = new TraceLog();
  log.add(events);
  const states = reduceNodeStates({}, log.events);
  const derivedMs = rep(() => time(() => {
    executionSummary(null, log.events, states);
    explainRun(null, log.events, states);
    missingEventCount(log.events);
  })[0]);

  // --- builder canvas: old per-event map vs new per-frame apply ---
  const oldCanvasMs = rep(() => time(() => {
    let nds = nodes;
    for (const e of events) {
      if (!e.node_id) continue;
      // Pre-Phase-22 BuilderPage: setNodes(nds => nds.map(...)) for every node event.
      if (e.event_type === "node_started" || e.event_type === "node_completed") {
        const status = e.event_type === "node_started" ? "running" : "completed";
        nds = nds.map((n) => (n.id === e.node_id ? { ...n, data: { ...n.data, runStatus: status } } : n));
      }
    }
    return nds;
  })[0]);
  const oldUpdates = events.filter((e) => e.node_id && (e.event_type === "node_started" || e.event_type === "node_completed")).length;
  let newUpdates = 0;
  let frames = 0;
  const newCanvasMs = rep(() => time(() => {
    newUpdates = 0;
    let nds = nodes;
    let prev: NodeStates = {};
    let st: NodeStates = {};
    frames = 0;
    for (let i = 0; i < events.length; i += FRAME) {
      frames += 1;
      st = reduceNodeStates(st, events.slice(i, i + FRAME));
      const next = applyNodeStates(nds, prev, st);
      if (next !== nds) newUpdates += 1;
      nds = next;
      prev = st;
    }
    return nds;
  })[0]);

  // --- run page rendering ---
  const [legacyMs, legacyHtml] = time(() => renderToString(<LegacyAllRows events={log.events} />));
  const legacyRenderMs = rep(() => time(() => renderToString(<LegacyAllRows events={log.events} />))[0]);
  const pagedProps = {
    events: log.events, nodeFilter: null, onClearNodeFilter: () => {}, selected: null, onSelect: () => {},
  };
  const [, pagedHtml] = time(() => renderToString(<TraceTimeline {...pagedProps} />));
  const pagedRenderMs = rep(() => time(() => renderToString(<TraceTimeline {...pagedProps} />))[0]);
  const runStart = timestampMicros(log.events[0].timestamp);
  const end = timestampMicros(log.events[log.events.length - 1].timestamp);
  // The waterfall pairs model and tool calls into spans from the whole trace.
  const spans = buildCallSpans(log.events);
  const spansMs = rep(() => time(() => buildCallSpans(log.events))[0]);
  const lanesProps = { states, events: log.events, runStart, now: end, selected: null, onSelect: () => {} };
  const [, lanesHtml] = time(() => renderToString(<NodeLanes {...lanesProps} />));
  const lanesRenderMs = rep(() => time(() => renderToString(<NodeLanes {...lanesProps} />))[0]);
  void legacyMs;

  const rows = (html: string) => (html.match(/<li/g) ?? []).length;
  return {
    events: events.length,
    nodes: NODES,
    parallel_wave: WAVE,
    trace_model_ms: {
      bulk_load_and_fold: bulkMs,
      live_arrival_total: Number(liveTotal.toFixed(2)),
      live_frame_p99: p99Frame,
      frame_size_events: FRAME,
      summary_explanations_gaps: derivedMs,
    },
    builder_canvas: {
      // Pure JS, node map only. "after" also folds model/tool/agent events
      // (the old code ignored them), so it does more work per event.
      before_per_event_js_ms: oldCanvasMs,
      after_per_frame_js_ms: newCanvasMs,
      // React renders: before, every WebSocket message (its own task, so not
      // batched) set state; after, at most one render per frame.
      before_renders: events.length,
      before_canvas_updates: oldUpdates,
      after_renders: frames,
      after_canvas_updates: newUpdates,
    },
    run_page_render: {
      before_show_all: { ms: legacyRenderMs, rows: rows(legacyHtml), html_kb: Math.round(legacyHtml.length / 1024) },
      after_paged: { ms: pagedRenderMs, rows: rows(pagedHtml), html_kb: Math.round(pagedHtml.length / 1024) },
      call_spans: { ms: spansMs, spans: spans.total },
      node_lanes: { ms: lanesRenderMs, lanes: (lanesHtml.match(/<button/g) ?? []).length, html_kb: Math.round(lanesHtml.length / 1024) },
    },
  };
}

const outIdx = process.argv.indexOf("--out");
const results = {
  generated_at: new Date().toISOString(),
  host: { node: process.version, platform: process.platform, arch: process.arch },
  method: "vite-node; median of 5 repetitions; renderToString measures markup generation, not browser layout/paint",
  scenarios: [scenario(20_000), scenario(100_000)],
};
console.log(JSON.stringify(results, null, 2));
if (outIdx > 0) {
  const path = process.argv[outIdx + 1];
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, `${JSON.stringify(results, null, 2)}\n`);
}
