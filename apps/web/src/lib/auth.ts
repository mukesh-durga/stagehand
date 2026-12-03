/**
 * Client-side session (Phase 20).
 *
 * - The access token (15 min) lives only in memory: a page script cannot find
 *   it in storage, and it disappears with the tab.
 * - The refresh token is an HttpOnly cookie that only `/auth/*` responses set.
 *   Scripts never see it.
 * - The CSRF token (an HMAC of the session id) and the user profile are kept in
 *   localStorage. On their own they grant nothing: a refresh needs the cookie
 *   too, and the server checks Origin.
 * - After a reload, or when the access token expires, `refreshAccessToken()`
 *   rotates the refresh cookie. Concurrent callers share one request; a 409
 *   (another tab just rotated the cookie) is retried.
 *
 * Refresh is coordinated so rotation never strands a session (audit A-P36-1):
 * - `keepalive`: a reload or full navigation used to abort the request after
 *   the server had rotated the token but before the browser stored the new
 *   cookie. The next page presented the old token, got 409s and was signed
 *   out (and, after the grace window, would have tripped reuse detection). A
 *   keepalive request outlives the page, so the rotated cookie is stored.
 * - Web Locks: tabs refresh one at a time, so they never present the same
 *   token concurrently; a tab that waited uses the cookie the other stored.
 * - Generation: a refresh that started before sign-out cannot restore the
 *   session when it completes.
 * - Another tab signing out (or in as someone else) drops this tab's token.
 * The server is unchanged: reuse detection and revocation are as strict as before.
 */
import { API_BASE_URL } from "@/lib/config";
import type { AuthUser, TokenResponse } from "@/types";

const USER_KEY = "stagehand_user";
const CSRF_KEY = "stagehand_csrf";
const LEGACY_TOKEN_KEY = "stagehand_access_token"; // pre-Phase-20 24 h token
export const SIGNED_OUT_EVENT = "stagehand:signed-out";

let accessToken: string | null = null;
let inflight: Promise<string | null> | null = null;
// Bumped by every sign-out; a refresh only applies if no sign-out happened meanwhile.
let generation = 0;
/**
 * Why the last refresh did not return a token. "unreachable" (network error,
 * 5xx, or another tab still rotating) keeps the session: the server never
 * said it ended, so the app should wait and retry rather than ask the user to
 * sign in again (which would orphan the live session).
 */
export type RefreshFailure = "unreachable" | "rejected" | null;
let lastFailure: RefreshFailure = null;
export function lastRefreshFailure(): RefreshFailure {
  return lastFailure;
}
const REFRESH_LOCK = "stagehand-auth-refresh";

function storage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

try {
  storage()?.removeItem(LEGACY_TOKEN_KEY);
} catch {
  // ignore
}

export function getToken(): string | null {
  return accessToken;
}

function getCsrf(): string | null {
  try {
    return storage()?.getItem(CSRF_KEY) ?? null;
  } catch {
    return null;
  }
}

export function getCurrentUser(): AuthUser | null {
  try {
    const raw = storage()?.getItem(USER_KEY);
    return raw ? (JSON.parse(raw) as AuthUser) : null;
  } catch {
    return null;
  }
}

/** A session may exist (it can be restored with the refresh cookie). */
export function hasSession(): boolean {
  return accessToken !== null || (getCurrentUser() !== null && getCsrf() !== null);
}

export function setSession(res: TokenResponse): void {
  accessToken = res.access_token;
  try {
    storage()?.setItem(USER_KEY, JSON.stringify(res.user));
    storage()?.setItem(CSRF_KEY, res.csrf_token);
  } catch {
    // A failed write must never block navigation; the session lasts for this tab.
  }
}

export function clearSession(): void {
  const had = hasSession();
  generation += 1;
  accessToken = null;
  try {
    storage()?.removeItem(USER_KEY);
    storage()?.removeItem(CSRF_KEY);
  } catch {
    // ignore
  }
  if (had && typeof window !== "undefined") window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function doRefresh(gen: number): Promise<string | null> {
  const csrf = getCsrf();
  if (!csrf) return null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    if (gen !== generation) return null; // signed out while waiting
    let res: Response;
    try {
      res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        // Completes even if this page unloads, so the rotated cookie is stored.
        keepalive: true,
        headers: { Accept: "application/json", "X-CSRF-Token": csrf },
      });
    } catch {
      lastFailure = "unreachable";
      return null; // offline: keep the session hint, the caller decides
    }
    if (res.status === 409) {
      await sleep(250 * (attempt + 1)); // another tab is rotating the cookie
      continue;
    }
    if (!res.ok) {
      const rejected = res.status === 401 || res.status === 403;
      lastFailure = rejected ? "rejected" : "unreachable";
      if (rejected && gen === generation) clearSession();
      return null;
    }
    const body = (await res.json()) as TokenResponse;
    if (gen !== generation) return null; // signed out mid-flight: do not resurrect
    lastFailure = null;
    setSession(body);
    return body.access_token;
  }
  lastFailure = "unreachable"; // still 409 after retries: another tab is mid-rotation
  return null;
}

/** Run `fn` while holding the cross-tab refresh lock (Web Locks), if available. */
function withRefreshLock<T>(fn: () => Promise<T>): Promise<T> {
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  if (!locks?.request) return fn();
  return locks.request(REFRESH_LOCK, fn) as Promise<T>;
}

/** Rotate the refresh cookie for a new access token (single flight, across tabs). */
export function refreshAccessToken(): Promise<string | null> {
  if (!inflight) {
    const gen = generation;
    inflight = withRefreshLock(() => doRefresh(gen)).finally(() => {
      inflight = null;
    });
  }
  return inflight;
}

// Another tab signed out, or signed in as someone else: this tab's access token
// belongs to a session it no longer shares.
if (typeof window !== "undefined") {
  window.addEventListener("storage", (e) => {
    if (e.key !== USER_KEY && e.key !== null) return;
    if (e.newValue === null) {
      if (accessToken !== null || e.oldValue !== null) {
        generation += 1;
        accessToken = null;
        window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
      }
    } else if (e.oldValue !== e.newValue) {
      accessToken = null; // the next request restores from the shared cookie
    }
  });
}

export async function ensureAccessToken(): Promise<string | null> {
  return accessToken ?? (hasSession() ? refreshAccessToken() : null);
}

/** End the session on the server (revokes it), then locally. */
export async function logout(): Promise<void> {
  // Let a refresh in flight settle first, so the cookie sent below is the
  // current one; the generation bump below stops it from restoring the session.
  if (inflight) await Promise.race([inflight.catch(() => null), sleep(3000)]);
  const csrf = getCsrf();
  const headers: Record<string, string> = {};
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  if (csrf) headers["X-CSRF-Token"] = csrf;
  try {
    await fetch(`${API_BASE_URL}/auth/logout`, { method: "POST", credentials: "include", headers });
  } catch {
    // Offline: the local session is still cleared; the server session expires.
  }
  clearSession();
}

/** True when signed in (alias kept for route guards). */
export function isAuthenticated(): boolean {
  return hasSession();
}
