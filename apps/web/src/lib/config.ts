export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

/**
 * Where file uploads are sent. Defaults to the API base. Set
 * VITE_UPLOAD_BASE_URL to the API's own https URL when the API is reached
 * through a same-origin proxy (e.g. a Vercel rewrite of /api) that limits
 * request bodies: uploads carry the bearer token, not the refresh cookie, so
 * they work cross-origin (the API must list this site in BACKEND_CORS_ORIGINS).
 */
export const UPLOAD_BASE_URL: string =
  (import.meta.env.VITE_UPLOAD_BASE_URL as string | undefined) ?? API_BASE_URL;

/** Source repository linked from the public pages (override with VITE_REPO_URL). */
export const REPO_URL: string =
  (import.meta.env.VITE_REPO_URL as string | undefined) ?? "https://github.com/mukesh-durga/stagehand";
