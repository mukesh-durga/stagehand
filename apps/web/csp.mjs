// Content-Security-Policy for the Stagehand web app (Phase 27).
//
// The SPA is static files plus calls to one API origin (HTTP and WebSocket).
// The policy is computed from VITE_API_BASE_URL at build time and:
//   * injected into index.html as a <meta> tag by vite.config.ts (works on
//     any static host, including `vite preview` and Vercel);
//   * sent as an HTTP header by `vite preview`, together with the directives a
//     <meta> policy cannot carry (frame-ancestors) and the other security
//     headers. vercel.json sends the same static headers in deployment.
//
// No inline scripts, no eval, no third-party origins: fonts are self-hosted,
// charts and animations are drawn by bundled code. React sets inline styles
// through the CSSOM, which style-src does not restrict, so 'unsafe-inline' is
// not needed for styles either.

/** @param {string | undefined} apiBaseUrl */
export function apiOrigins(apiBaseUrl) {
  const url = new URL(apiBaseUrl || "http://localhost:8000");
  const ws = url.protocol === "https:" ? "wss:" : "ws:";
  return [url.origin, `${ws}//${url.host}`];
}

/**
 * @param {{ apiBaseUrl?: string, forMeta?: boolean }} opts
 * @returns {string}
 */
export function buildCsp({ apiBaseUrl, forMeta = false } = {}) {
  const [http, ws] = apiOrigins(apiBaseUrl);
  const directives = {
    "default-src": ["'self'"],
    "script-src": ["'self'"],
    "style-src": ["'self'"],
    "img-src": ["'self'", "data:", "blob:"],
    "font-src": ["'self'", "data:"],
    "connect-src": ["'self'", http, ws],
    "worker-src": ["'self'", "blob:"],
    "manifest-src": ["'self'"],
    "media-src": ["'self'"],
    "object-src": ["'none'"],
    "frame-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
  };
  if (!forMeta) directives["frame-ancestors"] = ["'none'"];
  return Object.entries(directives)
    .map(([k, v]) => `${k} ${[...new Set(v)].join(" ")}`)
    .join("; ");
}

/** Headers for the static host (preview server; mirrored in vercel.json). */
export function securityHeaders(apiBaseUrl) {
  return {
    "Content-Security-Policy": buildCsp({ apiBaseUrl }),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
  };
}
