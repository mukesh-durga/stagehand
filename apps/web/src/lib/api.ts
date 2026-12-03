import type {
  Artifact,
  ArtifactKind,
  CredentialCreatePayload,
  ModelCapabilities,
  ProviderCatalogEntry,
  ProviderCredential,
  QuotaStatus,
  AuthSessionInfo,
  AuthUser,
  BillingStatus,
  CheckoutSession,
  CloneTemplateRequest,
  DbHealthResponse,
  EvalRequest,
  EvalResult,
  HealthResponse,
  NodeExecution,
  OpsOverview,
  ToolCatalogEntry,
  ToolReceipt,
  ModelCatalog,
  RoutingStat,
  RunConfig,
  RunDiffResponse,
  SigninPayload,
  SignupPayload,
  Template,
  TokenResponse,
  TraceEvent,
  UsageEvent,
  UsageSummary,
  Workflow,
  WorkflowCreatePayload,
  WorkflowRun,
  WorkflowUpdatePayload,
  WorkflowVersion,
} from "@/types";
import { clearSession, ensureAccessToken, getToken, refreshAccessToken } from "@/lib/auth";
import { API_BASE_URL, UPLOAD_BASE_URL } from "@/lib/config";

export { API_BASE_URL };

/** Endpoints that set or use the HttpOnly refresh cookie (sent with credentials). */
const COOKIE_PATHS = new Set(["/auth/signup", "/auth/signin", "/auth/refresh", "/auth/logout"]);

/** Error carrying the HTTP status and the backend's `detail` message. */
export class ApiError extends Error {
  status: number;
  /** The parsed error body, when JSON (e.g. a 429 quota body with reset time and options). */
  body: unknown;

  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await send(path, options);
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

/** Perform a request; resolves with the OK response, throws ApiError otherwise. */
async function send(path: string, options: RequestInit = {}, retried = false): Promise<Response> {
  const cookieAuth = COOKIE_PATHS.has(path);
  // After a reload the access token is gone; restore it from the refresh cookie.
  const token = cookieAuth ? getToken() : await ensureAccessToken();
  const headers: Record<string, string> = {
    Accept: "application/json",
    // FormData sets its own multipart boundary.
    ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...((options.headers as Record<string, string> | undefined) ?? {}),
  };

  let res: Response;
  try {
    const base = path === "/artifacts" && options.method === "POST" ? UPLOAD_BASE_URL : API_BASE_URL;
    res = await fetch(`${base}${path}`, {
      ...options,
      headers,
      credentials: cookieAuth ? "include" : "same-origin",
    });
  } catch {
    throw new ApiError(0, "Cannot reach the backend API.");
  }

  // Expired access token (or revoked session): refresh once and retry.
  if (res.status === 401 && !cookieAuth && !retried) {
    if (await refreshAccessToken()) return send(path, options, true);
    clearSession();
  }

  if (!res.ok) {
    let detail: string | undefined;
    let body: unknown;
    try {
      body = await res.json();
      const b = body as { detail?: unknown };
      const d = b.detail as { message?: unknown } | string | { msg?: string }[] | undefined;
      if (typeof d === "string") {
        detail = d;
      } else if (d && !Array.isArray(d) && typeof d.message === "string") {
        // Structured errors, e.g. 429 queue_full with retry guidance.
        detail = d.message;
      } else if (Array.isArray(d)) {
        detail = d
          .map((d: { msg?: string }) => d.msg ?? JSON.stringify(d))
          .join("; ");
      }
    } catch {
      // ignore non-JSON error bodies
    }
    throw new ApiError(res.status, detail ?? `Request failed (${res.status})`, body);
  }
  return res;
}

// --- health ---

export function healthCheck(): Promise<HealthResponse> {
  return request<HealthResponse>("/health");
}

/** Redis and ClickHouse health (public endpoints; status only, no details). */
export function serviceHealth(service: "redis" | "clickhouse"): Promise<{ status: string }> {
  return request<{ status: string }>(`/health/${service}`);
}

export function dbHealthCheck(): Promise<DbHealthResponse> {
  return request<DbHealthResponse>("/health/db");
}

// --- auth ---

export function authSignup(payload: SignupPayload): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/signup", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function authSignin(payload: SigninPayload): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/signin", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function authMe(): Promise<AuthUser> {
  return request<AuthUser>("/auth/me");
}

export function listSessions(): Promise<AuthSessionInfo[]> {
  return request<AuthSessionInfo[]>("/auth/sessions");
}

export function revokeSession(sessionId: string): Promise<void> {
  return request<void>(`/auth/sessions/${sessionId}`, { method: "DELETE" });
}

export function logoutEverywhere(): Promise<{ revoked_sessions: number }> {
  return request<{ revoked_sessions: number }>("/auth/logout-all", { method: "POST" });
}

// --- workflows ---

export function listWorkflows(): Promise<Workflow[]> {
  return request<Workflow[]>("/workflows");
}

export function getWorkflow(id: string): Promise<Workflow> {
  return request<Workflow>(`/workflows/${id}`);
}

export function createWorkflow(payload: WorkflowCreatePayload): Promise<Workflow> {
  return request<Workflow>("/workflows", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateWorkflow(
  id: string,
  payload: WorkflowUpdatePayload,
): Promise<Workflow> {
  return request<Workflow>(`/workflows/${id}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function deleteWorkflow(id: string): Promise<void> {
  return request<void>(`/workflows/${id}`, { method: "DELETE" });
}

export function getWorkflowVersions(id: string): Promise<WorkflowVersion[]> {
  return request<WorkflowVersion[]>(`/workflows/${id}/versions`);
}

// --- runs ---

export function createRun(
  workflowId: string,
  input: Record<string, unknown>,
  runConfig?: RunConfig,
): Promise<WorkflowRun> {
  return request<WorkflowRun>(`/workflows/${workflowId}/run`, {
    method: "POST",
    body: JSON.stringify(runConfig ? { input, run_config: runConfig } : { input }),
  });
}

export function getOpsOverview(hours = 24): Promise<OpsOverview> {
  return request<OpsOverview>(`/ops/overview?hours=${hours}`);
}

export function cancelRun(runId: string): Promise<WorkflowRun> {
  return request<WorkflowRun>(`/runs/${runId}/cancel`, { method: "POST" });
}

export function getRun(runId: string): Promise<WorkflowRun> {
  return request<WorkflowRun>(`/runs/${runId}`);
}

export function getRunTrace(runId: string): Promise<TraceEvent[]> {
  return request<TraceEvent[]>(`/runs/${runId}/trace`);
}

export interface TracePage {
  events: TraceEvent[];
  /** All events in the run's stored trace (not just this page). */
  total: number;
}

/** One window of the ordered, de-duplicated stored trace. */
export async function getRunTracePage(runId: string, offset: number, limit: number): Promise<TracePage> {
  const res = await send(`/runs/${runId}/trace?offset=${offset}&limit=${limit}`);
  const events = (await res.json()) as TraceEvent[];
  const header = Number(res.headers.get("X-Trace-Total"));
  return { events, total: Number.isFinite(header) && header > 0 ? header : offset + events.length };
}

export function listRuns(workflowId?: string): Promise<WorkflowRun[]> {
  const qs = workflowId ? `?workflow_id=${encodeURIComponent(workflowId)}` : "";
  return request<WorkflowRun[]>(`/runs${qs}`);
}

export function replayRun(runId: string): Promise<WorkflowRun> {
  return request<WorkflowRun>(`/runs/${runId}/replay`, { method: "POST" });
}

export function getRunReplays(runId: string): Promise<WorkflowRun[]> {
  return request<WorkflowRun[]>(`/runs/${runId}/replays`);
}

/** Tool registry with safety metadata (side effects, idempotency, reconciliation). */
export function listTools(): Promise<ToolCatalogEntry[]> {
  return request<ToolCatalogEntry[]>("/tools");
}

export function getRunToolReceipts(runId: string): Promise<ToolReceipt[]> {
  return request<ToolReceipt[]>(`/runs/${runId}/tool-receipts`);
}

export function resolveToolReceipt(
  runId: string,
  receiptId: string,
  body: { outcome: "succeeded" | "failed"; result?: Record<string, unknown>; note?: string },
): Promise<ToolReceipt> {
  return request<ToolReceipt>(`/runs/${runId}/tool-receipts/${receiptId}/resolve`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function resumeRun(runId: string): Promise<WorkflowRun> {
  return request<WorkflowRun>(`/runs/${runId}/resume`, { method: "POST" });
}

/** Durable step checkpoints (attempt history, worker, fencing token, usage). */
export function getRunNodes(runId: string): Promise<NodeExecution[]> {
  return request<NodeExecution[]>(`/runs/${runId}/nodes`);
}

export function diffRuns(
  runId: string,
  otherRunId: string,
): Promise<RunDiffResponse> {
  return request<RunDiffResponse>(`/runs/${runId}/diff/${otherRunId}`);
}

// --- evals ---

export function runEval(runId: string, payload: EvalRequest): Promise<EvalResult[]> {
  return request<EvalResult[]>(`/runs/${runId}/eval`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getRunEvals(runId: string): Promise<EvalResult[]> {
  return request<EvalResult[]>(`/runs/${runId}/evals`);
}

// --- routing ---

export function getModelCatalog(): Promise<ModelCatalog> {
  return request<ModelCatalog>("/models");
}

/** Per-model capability states (verified by a recorded probe, declared, simulated, failed). */
export function getModelCapabilities(): Promise<ModelCapabilities> {
  return request<ModelCapabilities>("/models/capabilities");
}

export function getRoutingStats(): Promise<RoutingStat[]> {
  return request<RoutingStat[]>("/routing/stats");
}

// --- templates ---

export function listTemplates(): Promise<Template[]> {
  return request<Template[]>("/templates");
}

export function getTemplate(slug: string): Promise<Template> {
  return request<Template>(`/templates/${slug}`);
}

export function cloneTemplate(
  slug: string,
  payload: CloneTemplateRequest = {},
): Promise<Workflow> {
  return request<Workflow>(`/templates/${slug}/clone`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// --- usage & billing ---

export function getUsageEvents(): Promise<UsageEvent[]> {
  return request<UsageEvent[]>("/usage/events");
}

export function getUsageSummary(): Promise<UsageSummary> {
  return request<UsageSummary>("/usage/summary");
}

export function backfillUsage(): Promise<{ inserted: number }> {
  return request<{ inserted: number }>("/usage/backfill", { method: "POST" });
}

export function getBillingStatus(): Promise<BillingStatus> {
  return request<BillingStatus>("/billing/status");
}

export function createCheckoutSession(): Promise<CheckoutSession> {
  return request<CheckoutSession>("/billing/create-checkout-session", {
    method: "POST",
  });
}

// --- artifacts (Phase 40) ---

export function uploadArtifact(file: File): Promise<Artifact> {
  const form = new FormData();
  form.append("file", file, file.name);
  return request<Artifact>("/artifacts", { method: "POST", body: form });
}

/** One page of the caller's artifacts, newest first (the API returns at most 500 per page). */
export function listArtifacts(kind?: ArtifactKind, page: { limit?: number; offset?: number } = {}): Promise<Artifact[]> {
  const q = new URLSearchParams();
  if (kind) q.set("kind", kind);
  if (page.limit !== undefined) q.set("limit", String(page.limit));
  if (page.offset) q.set("offset", String(page.offset));
  const qs = q.toString();
  return request<Artifact[]>(`/artifacts${qs ? `?${qs}` : ""}`);
}

export function getArtifact(id: string): Promise<Artifact & Record<string, unknown>> {
  return request<Artifact & Record<string, unknown>>(`/artifacts/${id}`);
}

export function deleteArtifact(id: string): Promise<void> {
  return request<void>(`/artifacts/${id}`, { method: "DELETE" });
}

/**
 * An artifact's preview (PNG) or content as a Blob. Fetched with the access
 * token: the endpoints are owner-scoped, so a plain <img src> cannot load them.
 */
export async function fetchArtifactBlob(id: string, which: "preview" | "content"): Promise<Blob> {
  const res = await send(`/artifacts/${id}/${which}`, { headers: { Accept: "*/*" } });
  return res.blob();
}

// --- personal model providers (BYOK, Phase 45a) ---

export function getProviderCatalog(): Promise<ProviderCatalogEntry[]> {
  return request<ProviderCatalogEntry[]>("/providers/catalog");
}

export function listCredentials(): Promise<ProviderCredential[]> {
  return request<ProviderCredential[]>("/providers/credentials");
}

export function getCredential(id: string): Promise<ProviderCredential> {
  return request<ProviderCredential>(`/providers/credentials/${id}`);
}

/** The key travels once, in this request body; no response ever contains it. */
export function createCredential(payload: CredentialCreatePayload): Promise<ProviderCredential> {
  return request<ProviderCredential>("/providers/credentials", { method: "POST", body: JSON.stringify(payload) });
}

export function updateCredential(
  id: string,
  payload: Partial<Pick<CredentialCreatePayload, "label" | "default_models" | "auto_route" | "daily_spend_limit_usd">>,
): Promise<ProviderCredential> {
  return request<ProviderCredential>(`/providers/credentials/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
}

export function rotateCredential(id: string, apiKey: string): Promise<ProviderCredential> {
  return request<ProviderCredential>(`/providers/credentials/${id}/rotate`, {
    method: "POST",
    body: JSON.stringify({ api_key: apiKey }),
  });
}

export function revokeCredential(id: string): Promise<ProviderCredential> {
  return request<ProviderCredential>(`/providers/credentials/${id}/revoke`, { method: "POST" });
}

export function deleteCredential(id: string): Promise<void> {
  return request<void>(`/providers/credentials/${id}`, { method: "DELETE" });
}

/** Queue a worker-side connectivity test (lists models; no generation). */
export function testCredential(id: string): Promise<{ task_id: string; status: string }> {
  return request(`/providers/credentials/${id}/test`, { method: "POST" });
}

export function discoverModels(
  id: string,
  probeModels: string[] = [],
): Promise<{ task_id: string; status: string }> {
  return request(`/providers/credentials/${id}/discover`, {
    method: "POST",
    body: JSON.stringify({ probe_models: probeModels, confirm_provider_charges: probeModels.length > 0 }),
  });
}

// --- quotas (Phase 45b) ---

export function getQuotaStatus(): Promise<QuotaStatus> {
  return request<QuotaStatus>("/usage/quotas");
}
