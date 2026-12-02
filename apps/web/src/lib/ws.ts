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
export const WS_BASE_URL =
  (import.meta.env.VITE_WS_BASE_URL as string | undefined) ??
  API_BASE_URL.replace(/^http/, "ws");

/** Build the ws(s):// URL for a run's trace stream. */
export function runTraceSocketUrl(runId: string): string {
  const base = WS_BASE_URL.replace(/\/+$/, "");
  return `${base}/ws/runs/${runId}`;
}

export interface TraceSocketHandlers {
  onEvent: (event: TraceEvent) => void;
  onOpen?: () => void;
  onError?: (event: Event) => void;
  onClose?: () => void;
}

export interface TraceConnection {
  close: () => void;
}

const TERMINAL = new Set(["run_completed", "run_failed", "run_cancelled", "run_needs_reconciliation"]);
const MAX_RECONNECTS = 6;

/**
 * Connect to a run's live trace WebSocket, reconnecting on unexpected drops.
 *
 * The server replays the run's events from an offset (`?after=<n>`), so a
 * reconnect resumes exactly where the stream stopped: no gaps, no duplicates.
 * Reconnects back off exponentially (0.5 s → 5 s) and stop after a terminal
 * event, a manual close, a not-found close (4404), or 6 attempts.
 *
 * Auth (Phase 20): the access token is in memory. After a reload it is first
 * restored from the refresh cookie. A 4401 close (expired token, or the
 * session ended) triggers one refresh; if that fails the stream stops.
 */
export function connectRunTrace(runId: string, handlers: TraceSocketHandlers): TraceConnection {
  let received = 0;
  let attempts = 0;
  let closedByUser = false;
  let finished = false;
  let socket: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;

  let authRetried = false;

  const open = () => {
    const token = getToken();
    if (!token && hasSession()) {
      // Reloaded page: restore the access token before connecting.
      void refreshAccessToken().then((restored) => {
        if (closedByUser) return;
        if (restored) connect(restored);
        else handlers.onClose?.();
      });
      return;
    }
    connect(token);
  };

  const connect = (token: string | null) => {
    // The token rides in the subprotocol header (not the URL, which ends up in logs).
    const url = `${runTraceSocketUrl(runId)}${received ? `?after=${received}` : ""}`;
    socket = new WebSocket(url, token ? ["bearer", token] : undefined);
    socket.onopen = () => {
      attempts = 0;
      authRetried = false;
      handlers.onOpen?.();
    };
    socket.onerror = (event) => handlers.onError?.(event);
    socket.onmessage = (message) => {
      let data: unknown;
      try {
        data = JSON.parse(message.data);
      } catch {
        return;
      }
      if (data && typeof data === "object" && "type" in data) return; // system message
      received += 1;
      const event = data as TraceEvent;
      if (TERMINAL.has(event.event_type)) finished = true;
      handlers.onEvent(event);
    };
    socket.onclose = (ev) => {
      if (ev.code === 4401 && !authRetried && !closedByUser && !finished) {
        authRetried = true; // token expired or session ended: one refresh, then give up
        void refreshAccessToken().then((fresh) => {
          if (closedByUser) return;
          if (fresh) connect(fresh);
          else handlers.onClose?.();
        });
        return;
      }
      const fatal = ev.code === 4401 || ev.code === 4404;
      if (closedByUser || finished || fatal || attempts >= MAX_RECONNECTS) {
        handlers.onClose?.();
        return;
      }
      const delay = Math.min(5000, 500 * 2 ** attempts);
      attempts += 1;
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
  };
}
