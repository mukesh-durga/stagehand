/** Artifacts, personal provider credentials and quotas (Phases 40, 45a, 45b). */

export type ArtifactKind = "image" | "document" | "audio" | "text";

export interface Artifact {
  id: string;
  kind: ArtifactKind;
  media_type: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  status: string;
  metadata: Record<string, unknown>;
  source: string | null;
  parent_id: string | null;
  created_at: string | null;
  expires_at: string | null;
}

export interface ProviderCatalogEntry {
  provider: string;
  name: string;
  base_url: string | null;
  custom_base_url: boolean;
  key_required: boolean;
  billing: string;
  /** False when this deployment has no credential storage configured. */
  available: boolean;
}

export type ModelRole = "light" | "strong" | "vision" | "embedding";

export interface ProbeResult {
  passed: boolean;
  detail: string;
  latency_ms: number;
}

/** Discovery result: listed models are "declared"; only a passed probe is "verified". */
export interface DiscoveredModels {
  discovered_at?: string;
  models?: { id: string; declared: Record<string, boolean> }[];
  probes?: Record<string, { probed_at: string; results: Record<string, ProbeResult> }>;
  note?: string;
}

export interface ProviderCredential {
  id: string;
  provider: string;
  provider_name: string;
  label: string;
  base_url: string | null;
  /** Last characters of the key only; the key itself is never returned. */
  secret_hint: string | null;
  status: "active" | "revoked" | string;
  default_models: Partial<Record<ModelRole, string | null>>;
  models: DiscoveredModels;
  auto_route: boolean;
  daily_spend_limit_usd: number | null;
  spend_limit_note: string;
  billing: string | null;
  last_test: { status: string | null; detail: string | null; latency_ms: number | null; at: string | null };
  created_at: string | null;
  rotated_at: string | null;
  revoked_at: string | null;
}

export interface CredentialCreatePayload {
  provider: string;
  label: string;
  api_key?: string;
  base_url?: string;
  default_models?: Partial<Record<ModelRole, string | null>>;
  auto_route?: boolean;
  daily_spend_limit_usd?: number | null;
}

export interface QuotaMetric {
  metric: string;
  label: string;
  used: number;
  in_flight: number;
  /** null when this user is exempt (operators). */
  limit: number | null;
  remaining: number | null;
  platform_used_ratio: number | null;
}

export interface QuotaOption {
  id: "wait" | "own_provider" | "self_host" | string;
  label: string;
}

export interface QuotaStatus {
  enabled: boolean;
  day: string;
  resets_at: string;
  reset_rule: string;
  exempt_from_user_limits: boolean;
  metrics: QuotaMetric[];
  provider_credentials: {
    credential_id: string;
    label: string;
    provider: string;
    estimated_spend_today_usd: number;
    in_flight_usd: number;
    daily_spend_limit_usd: number | null;
  }[];
  notes: string[];
  options_when_exhausted: QuotaOption[];
}

/** Body of a 429 quota_exceeded response. */
export interface QuotaExceededBody {
  detail: string;
  quota: { metric: string; scope: string; limit: number; used: number; reset_at: string; retry_after_s: number };
  options: QuotaOption[];
}

export type CapabilityState = "verified" | "declared" | "simulated" | "failed";

/** One model or processor from GET /models/capabilities (merged across live workers). */
export interface ModelCapabilityEntry {
  model: string;
  provider: string;
  kind: "model" | "processor";
  capabilities: Record<string, CapabilityState>;
  input_modalities: string[];
  output_modalities: string[];
  context_length: number | null;
  available: boolean;
  resources: Record<string, unknown>;
  verified_at: string | null;
  roles: string[];
  notes: string[];
  workers: string[];
}

export interface ModelCapabilities {
  workers_reporting: number;
  models: ModelCapabilityEntry[];
  states: Record<CapabilityState, string>;
}
