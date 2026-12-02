import { useEffect, useMemo, useReducer, useRef, useState } from "react";

import { missingEventCount, type NodeStates } from "@/lib/runTrace";
import { RunTraceFeed } from "@/lib/runTraceFeed";
import type { StreamState } from "@/lib/ws";
import type { TraceEvent } from "@/types";

export interface RunTraceView {
  events: TraceEvent[];
  states: NodeStates;
  /** null when not streaming. */
  stream: StreamState | null;
  streamDetail?: string;
  /** Stored events (all pages), as reported by the API. */
  historyTotal: number | null;
  historyLoading: boolean;
  historyError: string | null;
  historyCapped: boolean;
  /** Events whose sequence numbers prove this view never received them. */
  missing: number;
  resume: () => void;
  reloadHistory: () => void;
}

interface Options {
  /** Load the stored trace (run page). The builder only streams. */
  history?: boolean;
  /**
   * The run record says the run is over. Trace rows are written in batches
   * (up to TRACE_FLUSH_INTERVAL_MS after the event), so a history read right
   * after the run ends can miss the last events, or all of them. While the
   * stored trace has no run-ending event, it is read again with backoff.
   */
  final?: boolean;
  /** Stream live events while true; turning it on again resumes the stream. */
  live: boolean;
  onEvents?: (fresh: TraceEvent[]) => void;
  onStreamStopped?: (state: StreamState) => void;
}

/**
 * React adapter for RunTraceFeed: one feed per run id, re-rendered at most
 * once per animation frame however many events arrive.
 */
export function useRunTrace(
  runId: string | null,
  { history = true, live, final = false, onEvents, onStreamStopped }: Options,
): RunTraceView {
  const [, rerender] = useReducer((x: number) => x + 1, 0);
  const callbacks = useRef({ onEvents, onStreamStopped });
  callbacks.current = { onEvents, onStreamStopped };

  // Created in an effect (not memoized) so StrictMode's mount/unmount/mount
  // disposes the first feed and keeps a live second one.
  const [feed, setFeed] = useState<RunTraceFeed | null>(null);
  useEffect(() => {
    if (!runId) {
      setFeed(null);
      return;
    }
    const f = new RunTraceFeed(runId, {
      history,
      onChange: rerender,
      onEvents: (fresh) => callbacks.current.onEvents?.(fresh),
      onStreamStopped: (state) => callbacks.current.onStreamStopped?.(state),
    });
    setFeed(f);
    void f.loadHistory();
    return () => f.dispose();
  }, [runId, history]);

  useEffect(() => {
    if (feed && live) feed.goLive(); // resumes if a stream already exists
  }, [feed, live]);

  const events = feed?.events ?? EMPTY;

  // Catch up with the batched trace writer once the run is over (see `final`).
  const settled = useRef(0);
  useEffect(() => { settled.current = 0; }, [feed]);
  const ended = events.some((e) => RUN_END.has(e.event_type));
  useEffect(() => {
    if (!feed || !history || !final || ended || feed.historyLoading || live) return;
    if (settled.current >= HISTORY_RETRIES) return;
    const delay = 300 * 2 ** settled.current;
    settled.current += 1;
    const t = setTimeout(() => void feed.loadHistory(), delay);
    return () => clearTimeout(t);
  }, [feed, history, final, ended, live, feed?.historyLoading, events.length]);
  // Gaps are only meaningful once nothing more is coming: while streaming they
  // are usually transient (the post-stream backfill fills them).
  const streaming = feed?.stream === "live" || feed?.stream === "connecting" || feed?.stream === "reconnecting";
  const complete = feed != null && (feed.historyTotal !== null || !history) && !feed.historyCapped && !feed.historyLoading;
  const missing = useMemo(
    () => (complete && !streaming ? missingEventCount(events) : 0),
    [events, complete, streaming],
  );
  return {
    events,
    states: feed?.states ?? NO_STATES,
    stream: feed?.stream ?? null,
    streamDetail: feed?.streamDetail,
    historyTotal: feed?.historyTotal ?? null,
    historyLoading: feed?.historyLoading ?? false,
    historyError: feed?.historyError ?? null,
    historyCapped: feed?.historyCapped ?? false,
    missing,
    resume: () => feed?.resume(),
    reloadHistory: () => void feed?.loadHistory(),
  };
}

const EMPTY: TraceEvent[] = [];
/** Events after which a run's trace is complete. */
const RUN_END = new Set(["run_completed", "run_failed", "run_cancelled", "run_needs_reconciliation"]);
/** 300 ms doubling: about 9 s in total, well past the default 500 ms flush interval. */
const HISTORY_RETRIES = 5;
const NO_STATES: NodeStates = {};
