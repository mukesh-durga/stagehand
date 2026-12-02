export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "http://localhost:8000";

/** Source repository linked from the public pages (override with VITE_REPO_URL). */
export const REPO_URL: string =
  (import.meta.env.VITE_REPO_URL as string | undefined) ?? "https://github.com/mukesh-durga/stagehand";
