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

/**
 * Origins the app connects to. A relative base ("/api", a same-origin
 * rewrite on the static host) is covered by 'self' and adds nothing; an
 * absolute one adds its http(s) origin and the matching ws(s) origin.
 * @param {string | undefined} base
 * @returns {string[]}
 */
function originsOf(base) {
  if (base && !/^[a-z][a-z0-9+.-]*:\/\//i.test(base)) return [];
  const url = new URL(base || "http://localhost:8000");
  const secure = url.protocol === "https:" || url.protocol === "wss:";
  return [`${secure ? "https:" : "http:"}//${url.host}`, `${secure ? "wss:" : "ws:"}//${url.host}`];
}

/** @param {string | undefined} apiBaseUrl */
export function apiOrigins(apiBaseUrl) {
  return originsOf(apiBaseUrl);
}

/**
 * @param {{ apiBaseUrl?: string, wsBaseUrl?: string, uploadBaseUrl?: string, forMeta?: boolean }} opts
 * @returns {string}
 */
export function buildCsp({ apiBaseUrl, wsBaseUrl, uploadBaseUrl, forMeta = false } = {}) {
  // Phase 61: with a same-origin /api rewrite, WebSockets (and optionally
  // uploads) go straight to the API host, so those origins are allowed too.
  const connect = [...originsOf(apiBaseUrl), ...(wsBaseUrl ? originsOf(wsBaseUrl) : []),
    ...(uploadBaseUrl ? originsOf(uploadBaseUrl) : [])];
  const directives = {
    "default-src": ["'self'"],
    "script-src": ["'self'"],
    "style-src": ["'self'"],
    "img-src": ["'self'", "data:", "blob:"],
    "font-src": ["'self'", "data:"],
    "connect-src": ["'self'", ...connect],
    "worker-src": ["'self'", "blob:"],
    "manifest-src": ["'self'"],
    // Audio previews play from blob: object URLs (the content endpoint needs the token).
    "media-src": ["'self'", "blob:"],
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

/**
 * Headers for the static host (preview server; mirrored in vercel.json).
 * @param {{ apiBaseUrl?: string, wsBaseUrl?: string, uploadBaseUrl?: string }} bases
 */
export function securityHeaders(bases) {
  return {
    "Content-Security-Policy": buildCsp(bases),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
  };
}
