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
 */
import { API_BASE_URL } from "@/lib/config";
import type { AuthUser, TokenResponse } from "@/types";

const USER_KEY = "stagehand_user";
const CSRF_KEY = "stagehand_csrf";
const LEGACY_TOKEN_KEY = "stagehand_access_token"; // pre-Phase-20 24 h token
export const SIGNED_OUT_EVENT = "stagehand:signed-out";

let accessToken: string | null = null;
let inflight: Promise<string | null> | null = null;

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

async function doRefresh(): Promise<string | null> {
  const csrf = getCsrf();
  if (!csrf) return null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    let res: Response;
    try {
      res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: { Accept: "application/json", "X-CSRF-Token": csrf },
      });
    } catch {
      return null; // offline: keep the session hint, the caller decides
    }
    if (res.status === 409) {
      await sleep(250 * (attempt + 1)); // another tab is rotating the cookie
      continue;
    }
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) clearSession();
      return null;
    }
    const body = (await res.json()) as TokenResponse;
    setSession(body);
    return body.access_token;
  }
  return null;
}

/** Rotate the refresh cookie for a new access token (single flight). */
export function refreshAccessToken(): Promise<string | null> {
  if (!inflight) {
    inflight = doRefresh().finally(() => {
      inflight = null;
    });
  }
  return inflight;
}

export async function ensureAccessToken(): Promise<string | null> {
  return accessToken ?? (hasSession() ? refreshAccessToken() : null);
}

/** End the session on the server (revokes it), then locally. */
export async function logout(): Promise<void> {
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
