/**
 * RunTraceFeed (Phase 22): one run's trace, merged from the stored history
 * (paged REST) and the live stream (WebSocket). Framework-free, so the merge,
 * batching, backfill and resume rules are unit tested; `useRunTrace` adapts
 * it to React.
 */
import { getRunTracePage, type TracePage } from "@/lib/api";
import { TraceLog, reduceNodeStates, type NodeStates } from "@/lib/runTrace";
import { connectRunTrace, type StreamState, type TraceConnection, type TraceSocketHandlers } from "@/lib/ws";
import type { TraceEvent } from "@/types";

/** Stored-trace page size; the API allows up to 20 000. */
export const HISTORY_PAGE = 2000;
/** Above this, stop loading history and say so (memory, not correctness). */
export const MAX_HISTORY_EVENTS = 100_000;
/** The trace store is written in batches: wait before the post-stream backfill. */
export const BACKFILL_DELAY_MS = 1500;

export interface FeedDeps {
  fetchPage: (runId: string, offset: number, limit: number) => Promise<TracePage>;
  connect: (runId: string, handlers: TraceSocketHandlers) => TraceConnection;
  /** Defer a flush; the browser uses requestAnimationFrame (one per frame). */
  schedule: (fn: () => void) => void;
  setTimer: (fn: () => void, ms: number) => unknown;
  clearTimer: (handle: unknown) => void;
}

const browserDeps = (): FeedDeps => ({
  fetchPage: getRunTracePage,
  connect: connectRunTrace,
  schedule:
    typeof requestAnimationFrame === "function"
      ? (fn) => void requestAnimationFrame(fn)
      : (fn) => void setTimeout(fn, 16),
  setTimer: (fn, ms) => setTimeout(fn, ms),
  clearTimer: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
});

export interface FeedOptions {
  /** Load the stored trace (run page) or only stream (builder). */
  history: boolean;
  /** Something visible changed: re-render. */
  onChange: () => void;
  /** New events after de-duplication (once each, in log order). */
  onEvents?: (fresh: TraceEvent[]) => void;
  /** The stream stopped: run ended, paused, or the connection gave up. */
  onStreamStopped?: (state: StreamState) => void;
}

export class RunTraceFeed {
  readonly log = new TraceLog();
  states: NodeStates = {};
  stream: StreamState | null = null;
  streamDetail: string | undefined;
  historyTotal: number | null = null;
  historyLoading = false;
  historyError: string | null = null;
  historyCapped = false;
  /** Times the canvas/page was asked to re-render (one per flushed batch). */
  flushes = 0;

  private pending: TraceEvent[] = [];
  private scheduled = false;
  private conn: TraceConnection | null = null;
  private loadToken = 0;
  private backfillTimer: unknown = null;
  private disposed = false;
  private readonly deps: FeedDeps;

  constructor(
    readonly runId: string,
    private readonly opts: FeedOptions,
    deps: Partial<FeedDeps> = {},
  ) {
    this.deps = { ...browserDeps(), ...deps };
  }

  get events(): TraceEvent[] {
    return this.log.events;
  }

  /** Queue events; they are applied together on the next scheduled flush. */
  enqueue(events: readonly TraceEvent[]): void {
    if (this.disposed || events.length === 0) return;
    this.pending.push(...events);
    if (!this.scheduled) {
      this.scheduled = true;
      this.deps.schedule(() => this.flush());
    }
  }

  flush(): void {
    this.scheduled = false;
    if (this.disposed) return;
    const batch = this.pending;
    this.pending = [];
    const fresh = this.log.add(batch);
    if (fresh.length === 0) return;
    // Fold in log order: a batch that sorted before the tail (a backfill, a
    // late event) refolds everything so the final state stays correct.
    this.states = this.log.lastAddAppended
      ? reduceNodeStates(this.states, this.log.events.slice(-fresh.length))
      : reduceNodeStates({}, this.log.events);
    this.flushes += 1;
    this.opts.onEvents?.(fresh);
    this.opts.onChange();
  }

  /** Load (or reload) every page of the stored trace. Newer loads supersede older ones. */
  async loadHistory(): Promise<void> {
    if (!this.opts.history || this.disposed) return;
    const token = ++this.loadToken;
    this.historyLoading = true;
    this.historyError = null;
    this.opts.onChange();
    try {
      let offset = 0;
      let total = Infinity;
      while (offset < total) {
        if (offset >= MAX_HISTORY_EVENTS) {
          this.historyCapped = true;
          break;
        }
        const page = await this.deps.fetchPage(this.runId, offset, HISTORY_PAGE);
        if (token !== this.loadToken || this.disposed) return;
        total = page.total;
        this.historyTotal = page.total;
        if (page.events.length === 0) break;
        this.enqueue(page.events);
        offset += page.events.length;
      }
    } catch (err) {
      if (token === this.loadToken) this.historyError = err instanceof Error ? err.message : "Failed to load the trace.";
    } finally {
      if (token === this.loadToken && !this.disposed) {
        this.historyLoading = false;
        this.opts.onChange();
      }
    }
  }

  /** Start streaming, or resume a paused/given-up stream from its offset. */
  goLive(): void {
    if (this.disposed) return;
    if (this.conn) {
      this.conn.resume();
      return;
    }
    this.conn = this.deps.connect(this.runId, {
      onEvent: (e) => this.enqueue([e]),
      onState: (state, detail) => {
        this.stream = state;
        this.streamDetail = detail;
        this.opts.onChange();
        if (state === "ended" || state === "paused" || state === "disconnected") {
          // Whatever the live list lacked (dropped, expired) is in the store.
          if (state !== "disconnected") this.scheduleBackfill();
          this.opts.onStreamStopped?.(state);
        }
      },
      onReset: () => this.scheduleBackfill(),
    });
  }

  resume(): void {
    this.conn?.resume();
  }

  private scheduleBackfill(): void {
    if (!this.opts.history) return;
    if (this.backfillTimer !== null) this.deps.clearTimer(this.backfillTimer);
    this.backfillTimer = this.deps.setTimer(() => {
      this.backfillTimer = null;
      void this.loadHistory();
    }, BACKFILL_DELAY_MS);
  }

  dispose(): void {
    this.disposed = true;
    this.loadToken += 1;
    this.conn?.close();
    this.conn = null;
    if (this.backfillTimer !== null) this.deps.clearTimer(this.backfillTimer);
  }
}
