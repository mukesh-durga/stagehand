import { getToken, hasSession, refreshAccessToken } from "@/lib/auth";
import { API_BASE_URL } from "@/lib/config";
import type { TraceEvent } from "@/types";

/**
 * Base ws(s):// URL for trace streams.
 *
 * Prefers VITE_WS_BASE_URL (set this in production when the WS origin differs
 * from the HTTP API, e.g. behind a proxy). Otherwise it is derived from
 * VITE_API_BASE_URL by swapping the http(s) scheme for ws(s) — so https:// API
 * URLs correctly yield wss:// in production while local http stays ws.
 */
export const WS_BASE_URL = wsBase(
  (import.meta.env.VITE_WS_BASE_URL as string | undefined) ?? API_BASE_URL.replace(/^http/, "ws"),
);

/** A relative base (e.g. "/api" behind a same-origin proxy) becomes an absolute
 * ws(s):// URL on this page's host. Behind a proxy that cannot carry WebSockets
 * (a Vercel rewrite), set VITE_WS_BASE_URL to the API's wss:// URL instead. */
export function wsBase(base: string, loc: { protocol: string; host: string } | undefined =
  typeof window === "undefined" ? undefined : window.location): string {
  if (!base.startsWith("/") || !loc) return base;
  return `${loc.protocol === "https:" ? "wss" : "ws"}://${loc.host}${base}`;
}

/** Build the ws(s):// URL for a run's trace stream. */
export function runTraceSocketUrl(runId: string): string {
  const base = WS_BASE_URL.replace(/\/+$/, "");
  return `${base}/ws/runs/${runId}`;
}

/** What the live view can tell the user about the stream itself. */
export type StreamState =
  | "connecting"
  | "live"
  | "reconnecting"
  | "paused" // run waits for reconciliation; resume() after it is resumed
  | "ended" // terminal event delivered, or the run finished
  | "disconnected"; // gave up (auth, not found, or retries exhausted); resume() retries

export interface TraceSocketHandlers {
  /** Each event once (de-duplicated by event_id), in stream order. */
  onEvent: (event: TraceEvent) => void;
  onState?: (state: StreamState, detail?: string) => void;
  /**
   * The server's live list was recreated (expired, Redis restarted): events
   * may exist only in the stored trace, so the caller should backfill.
   */
  onReset?: () => void;
  onOpen?: () => void;
  onError?: (event: Event) => void;
  onClose?: () => void;
}

export interface TraceConnection {
  close: () => void;
  /** Reconnect from the last offset (after a pause or a give-up). */
  resume: () => void;
}

const TERMINAL = new Set(["run_completed", "run_failed", "run_cancelled"]);
const MAX_RECONNECTS = 6;

/**
 * Connect to a run's live trace WebSocket, reconnecting on unexpected drops.
 *
 * Delivery (Phase 22): each event carries its `stream_offset`; a reconnect
 * asks for `?after=<offset+1>&last_event_id=<id>`, so the server resumes
 * exactly where the stream stopped, or reports `stream_reset` if its list was
 * recreated. Events are de-duplicated by `event_id`, so at-least-once delivery
 * never shows an event twice. Reconnects back off exponentially (0.5 s → 5 s)
 * and stop after a terminal event, a manual close, a not-found close (4404),
 * or 6 attempts; `resume()` starts again.
 *
 * A run paused for reconciliation is not finished: the server closes with
 * `paused`, and the caller calls `resume()` once the run is resumed.
 *
 * Auth (Phase 20): the access token is in memory. After a reload it is first
 * restored from the refresh cookie. A 4401 close (expired token, or the
 * session ended) triggers one refresh; if that fails the stream stops.
 */
export function connectRunTrace(runId: string, handlers: TraceSocketHandlers): TraceConnection {
  let nextOffset = 0;
  let lastEventId: string | null = null;
  const seen = new Set<string>();
  let attempts = 0;
  let closedByUser = false;
  let stopped = false; // terminal, paused, or gave up: no automatic reconnect
  let socket: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let authRetried = false;

  const setState = (state: StreamState, detail?: string) => handlers.onState?.(state, detail);

  const stop = (state: StreamState, detail?: string) => {
    stopped = true;
    setState(state, detail);
    handlers.onClose?.();
  };

  const open = () => {
    const token = getToken();
    if (!token && hasSession()) {
      // Reloaded page: restore the access token before connecting.
      void refreshAccessToken().then((restored) => {
        if (closedByUser) return;
        if (restored) connect(restored);
        else stop("disconnected", "signed out");
      });
      return;
    }
    connect(token);
  };

  const connect = (token: string | null) => {
    // The token rides in the subprotocol header (not the URL, which ends up in logs).
    const params = nextOffset
      ? `?after=${nextOffset}${lastEventId ? `&last_event_id=${encodeURIComponent(lastEventId)}` : ""}`
      : "";
    const ws = new WebSocket(`${runTraceSocketUrl(runId)}${params}`, token ? ["bearer", token] : undefined);
    socket = ws;
    setState(attempts ? "reconnecting" : "connecting");
    ws.onopen = () => {
      attempts = 0;
      authRetried = false;
      setState("live");
      handlers.onOpen?.();
    };
    ws.onerror = (event) => handlers.onError?.(event);
    ws.onmessage = (message) => {
      let data: unknown;
      try {
        data = JSON.parse(message.data);
      } catch {
        return;
      }
      if (!data || typeof data !== "object") return;
      if ("type" in data) {
        const sys = data as { type: string; status?: string | null; reason?: string };
        if (sys.type === "stream_reset") {
          nextOffset = 0;
          lastEventId = null;
          handlers.onReset?.();
        } else if (sys.type === "paused" || (sys.type === "end" && sys.status === "needs_reconciliation")) {
          stopped = true;
          setState("paused", sys.reason);
        } else if (sys.type === "end" && sys.reason !== "session ended") {
          // ("session ended" is followed by a 4401 close, handled below.)
          stopped = true;
          setState("ended", sys.reason);
        }
        return;
      }
      const event = data as TraceEvent;
      if (typeof event.stream_offset === "number") nextOffset = event.stream_offset + 1;
      else nextOffset += 1; // older servers: offsets are implicit
      lastEventId = event.event_id;
      if (seen.has(event.event_id)) return;
      seen.add(event.event_id);
      if (TERMINAL.has(event.event_type)) stopped = true;
      handlers.onEvent(event);
      if (TERMINAL.has(event.event_type)) setState("ended");
    };
    ws.onclose = (ev) => {
      if (ws !== socket) return; // a superseded socket (resume() replaced it)
      if (ev.code === 4401 && !authRetried && !closedByUser && !stopped) {
        authRetried = true; // token expired or session ended: one refresh, then give up
        void refreshAccessToken().then((fresh) => {
          if (closedByUser) return;
          if (fresh) connect(fresh);
          else stop("disconnected", "signed out");
        });
        return;
      }
      if (closedByUser) {
        handlers.onClose?.();
        return;
      }
      if (stopped) {
        handlers.onClose?.();
        return;
      }
      if (ev.code === 4401 || ev.code === 4404) {
        stop("disconnected", ev.code === 4404 ? "run not found" : "signed out");
        return;
      }
      if (attempts >= MAX_RECONNECTS) {
        stop("disconnected", "connection lost");
        return;
      }
      const delay = Math.min(5000, 500 * 2 ** attempts);
      attempts += 1;
      setState("reconnecting");
      timer = setTimeout(open, delay);
    };
  };

  open();
  return {
    close: () => {
      closedByUser = true;
      if (timer) clearTimeout(timer);
      socket?.close();
    },
    resume: () => {
      if (closedByUser) return;
      if (timer) clearTimeout(timer);
      stopped = false;
      attempts = 0;
      authRetried = false;
      const previous = socket;
      socket = null;
      previous?.close();
      open();
    },
  };
}
