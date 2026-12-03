/** Workflow domain types, aligned with the backend Pydantic schemas (Milestone 2). */

export type WorkflowNodeType =
  | "input"
  | "agent"
  | "tool"
  | "router"
  | "output"
  // multimodal steps (Phases 41-44): read uploaded artifacts named in input.artifacts
  | "vision"
  | "document"
  | "transcribe"
  | "retrieve";

/** Which models a step may use (Phase 45c; docs/multimodal/routing.md). */
export type ResourceMode = "free_only" | "byok_only" | "auto";

export type ModelPolicy = "cheap" | "strong" | "adaptive";

// How an adaptive agent step picks its model (Phase 18; docs/routing.md).
export type RoutingPolicyType =
  | "ucb1"
  | "sliding_window_ucb"
  | "discounted_ucb"
  | "rule"
  | "always_cheap"
  | "always_strong";

export interface RoutingPolicyConfig {
  type?: RoutingPolicyType;
  exploration?: number;
  window?: number;
  gamma?: number;
  rules?: unknown[];
  default?: string;
}

/** A declarative branch condition (validated server-side; never evaluated as code). */
export type RouterCondition =
  | { all: RouterCondition[] }
  | { any: RouterCondition[] }
  | { not: RouterCondition }
  | { field: string; op: string; value?: unknown; ci?: boolean };

export interface RouterBranch {
  id: string;
  label?: string;
  condition: RouterCondition;
}

export type DocumentMode = "auto" | "native" | "ocr" | "vision" | "combined";

export interface DocumentField {
  name: string;
  type: "string" | "number" | "integer" | "date" | "boolean";
  description?: string;
}

export interface WorkflowNodeConfig {
  label: string;
  // agent
  prompt?: string;
  modelPolicy?: ModelPolicy;
  /** Pin an exact model (e.g. an installed Ollama model); overrides modelPolicy. */
  model?: string;
  maxTokens?: number;
  temperature?: number;
  /** "json" or a JSON Schema: the parsed object is exposed as `json` downstream. */
  responseFormat?: "json" | Record<string, unknown>;
  routingPolicy?: RoutingPolicyConfig;
  inputTemplate?: string;
  allowedTools?: string[];
  // dynamic tool use (Phase 16; see docs/agents.md)
  executionMode?: "single" | "tools";
  maxIterations?: number;
  maxToolCalls?: number;
  onLimit?: "final_answer" | "fail";
  toolCallMode?: "auto" | "native" | "structured";
  maxRetries?: number;
  timeoutMs?: number;
  fallbackModel?: string;
  // mock-only failure triggers (for testing retry/fallback)
  failTimes?: number;
  forceFailure?: boolean;
  // tool
  toolName?: string;
  expression?: string;
  query?: string;
  // router (conditional control flow; see docs/router.md)
  condition?: string; // legacy free-text note (pass-through router)
  branches?: RouterBranch[];
  default?: string | null;
  /** router: first_match | all_matches; document: how pages are read. */
  mode?: "first_match" | "all_matches" | DocumentMode;
  // multimodal steps (vision, document, transcribe, retrieve)
  /** Names in the run's input.artifacts this step reads (empty = all of them). */
  artifacts?: string | string[];
  /** document: the fields to extract. */
  fields?: DocumentField[];
  /** transcribe: ISO language code, or "auto". */
  language?: string;
  /** retrieve */
  topK?: number;
  minScore?: number;
  scope?: "run" | "library";
  /** Which models the step may use; free_only never leaves Stagehand-hosted models. */
  resourceMode?: ResourceMode;
  /** Pin one of your own provider credentials (BYOK) for this step. */
  credentialId?: string;
  // input / output
  inputKey?: string;
  outputKey?: string;
  // backend stores config as an arbitrary object
  [key: string]: unknown;
}

export interface WorkflowNode {
  id: string;
  type: WorkflowNodeType;
  position: { x: number; y: number };
  config: WorkflowNodeConfig;
}

export interface WorkflowEdge {
  id: string;
  source: string;
  target: string;
  condition?: string | null;
  sourceHandle?: string | null;
}

export interface WorkflowGraph {
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
}

export interface Workflow {
  id: string;
  name: string;
  description: string | null;
  current_version_id: string | null;
  current_version_number: number | null;
  graph: WorkflowGraph;
  created_at: string;
  updated_at: string;
}

export interface WorkflowVersion {
  id: string;
  workflow_id: string;
  version_number: number;
  graph: WorkflowGraph;
  created_at: string;
}

export interface WorkflowCreatePayload {
  name: string;
  description?: string | null;
  graph: WorkflowGraph;
}

export interface WorkflowUpdatePayload {
  name?: string;
  description?: string | null;
  graph?: WorkflowGraph;
}

export interface WorkflowRun {
  id: string;
  workflow_id: string;
  workflow_version_id: string;
  status: string;
  replay_of_run_id: string | null;
  input: Record<string, unknown>;
  output: Record<string, unknown> | null;
  error_message: string | null;
  total_latency_ms: number | null;
  total_input_tokens: number | null;
  total_output_tokens: number | null;
  estimated_cost_usd: number | null;
  termination_reason?: string | null;
  run_config?: RunConfig | null;
  budget?: RunBudget | null;
  attempt_count?: number;
  recovered?: boolean;
  lease_owner?: string | null;
  lease_expires_at?: string | null;
  last_heartbeat_at?: string | null;
  dispatched_at?: string | null;
  cancel_requested_at?: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface NodeAttempt {
  worker_id?: string;
  fencing_token?: number;
  run_attempt?: number;
  started_at?: string;
  ended_at?: string;
  status?: string;
  error?: string;
}

/** A durable step checkpoint (one per run + node). */
export interface NodeExecution {
  node_id: string;
  node_type: string;
  invocation_id: string;
  status: string;
  attempt_count: number;
  attempts: NodeAttempt[];
  depends_on: string[];
  input: unknown;
  output: unknown;
  error_message: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number | null;
  worker_id: string | null;
  fencing_token: number;
  started_at: string | null;
  completed_at: string | null;
}

export interface ToolCatalogEntry {
  name: string;
  description: string;
  side_effect: boolean;
  idempotency: "natural" | "transactional" | "key" | "none" | string;
  reconciliation: "not_needed" | "lookup" | "manual" | string;
  timeout_ms: number;
  max_retries: number;
  input_schema: Record<string, unknown>;
  output_schema: Record<string, unknown>;
}

/** Durable record of a side-effecting tool invocation. */
export interface ToolReceipt {
  id: string;
  run_id: string;
  node_id: string;
  tool_name: string;
  idempotency_key: string;
  input_fingerprint: string;
  input: unknown;
  state: "started" | "succeeded" | "failed" | "unknown" | string;
  result: unknown;
  external_receipt_id: string | null;
  attempts: Record<string, unknown>[];
  error_message: string | null;
  reconciliation_state: "not_required" | "required" | "resolved" | string;
  resolution: string | null;
  resolution_note: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RunConfig {
  max_steps?: number | null;
  max_runtime_seconds?: number | null;
  max_cost_usd?: number | null;
  max_tokens?: number | null;
}

/** Budget limits and consumption; consumed includes conservative estimates. */
export interface RunBudget {
  limit_usd: number | null;
  consumed_usd: number;
  remaining_usd: number | null;
  limit_tokens: number | null;
  consumed_tokens: number;
  remaining_tokens: number | null;
  reserved_usd: number;
  overrun_usd: number;
  utilization: number | null;
  cost_sources: string[];
}

/** Backwards-compatible alias (the run-create endpoint returns the full run). */
export type WorkflowRunResponse = WorkflowRun;

export type NodeRunStatus =
  | "skipped" // not on a selected router branch
  | "waiting" // dependencies not yet complete
  | "running"
  | "completed"
  | "reused" // checkpoint from an earlier attempt (recovery)
  | "failed"
  | "cancelled"
  | "not_run" // never started (run stopped first)
  | "needs_reconciliation";

export interface TraceEvent {
  event_id: string;
  run_id: string;
  workflow_id: string;
  workflow_version_id: string;
  node_id: string;
  event_type: string;
  status: string;
  timestamp: string;
  latency_ms: number;
  model_name: string;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
  tool_name: string;
  retry_count: number;
  error_message: string;
  metadata_json: Record<string, unknown>;
  /** Live stream only: the event's index in the run's live list (Phase 22). */
  stream_offset?: number;
}

// --- run diff (Milestone 13) ---

export interface RunDiffSummary {
  status_changed: boolean;
  workflow_version_changed: boolean;
  latency_delta_ms: number;
  input_tokens_delta: number;
  output_tokens_delta: number;
  cost_delta: number;
  error_changed: boolean;
  model_changed: boolean;
  tool_changed: boolean;
  retry_count_delta: number;
  fallback_changed: boolean;
}

export interface NodeDiff {
  node_id: string;
  status_a: string;
  status_b: string;
  status_changed: boolean;
  model_a: string;
  model_b: string;
  model_changed: boolean;
  tool_a: string;
  tool_b: string;
  tool_changed: boolean;
  latency_a_ms: number;
  latency_b_ms: number;
  latency_delta_ms: number;
  input_tokens_a: number;
  input_tokens_b: number;
  output_tokens_a: number;
  output_tokens_b: number;
  cost_a: number;
  cost_b: number;
  cost_delta: number;
  retry_count_a: number;
  retry_count_b: number;
  fallback_used_a: boolean;
  fallback_used_b: boolean;
  error_a: string;
  error_b: string;
  output_summary_a: string;
  output_summary_b: string;
}

export interface EventDiff {
  event_type: string;
  node_id: string;
  count_a: number;
  count_b: number;
  changed: boolean;
  details: string;
}

export interface OutputDiff {
  changed: boolean;
  output_a_summary: string;
  output_b_summary: string;
}

export interface RunDiffResponse {
  run_a: WorkflowRun;
  run_b: WorkflowRun;
  summary: RunDiffSummary;
  node_diffs: NodeDiff[];
  event_diffs: EventDiff[];
  output_diff: OutputDiff;
}

// --- eval harness (Milestone 14) ---

export interface EvalRequest {
  eval_types?: string[];
  expected_output?: unknown;
  expected_schema?: Record<string, unknown>;
  expected_tools?: string[];
  max_latency_ms?: number;
  max_cost_usd?: number;
  judge_prompt?: string;
}

export interface EvalResult {
  id: string;
  run_id: string;
  workflow_id: string;
  workflow_version_id: string;
  eval_type: string;
  success_score: number;
  tool_correctness_score: number | null;
  format_score: number | null;
  quality_score: number | null;
  cost_score: number | null;
  latency_score: number | null;
  passed: boolean;
  feedback: string | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

// --- usage & billing (Milestone 17) ---

export interface UsageEvent {
  id: string;
  run_id: string | null;
  workflow_id: string | null;
  workflow_version_id: string | null;
  event_type: string;
  model_name: string | null;
  tool_name: string | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  quantity: number;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface UsageSummary {
  total_runs: number;
  total_model_calls: number;
  total_tool_calls: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
  total_estimated_cost_usd: number;
  cost_by_model: Record<string, number>;
  cost_by_workflow: Record<string, number>;
  usage_by_day: Record<string, number>;
  /** Model calls grouped by who charges for them (local, simulated, your provider, ...). */
  by_charge_class?: Record<string, ChargeClassUsage>;
}

export interface ChargeClassUsage {
  label: string;
  calls: number;
  tokens: number;
  estimated_cost_usd: number;
  provider_reported_calls: number;
}

export interface BillingStatus {
  mode: string;
  stripe_configured: boolean;
  customer_id: string | null;
  checkout_url: string | null;
  status: string;
}

export interface CheckoutSession {
  mode: string;
  checkout_url: string;
  session_id: string | null;
}

// --- templates (Milestone 16) ---

export interface Template {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  category: string | null;
  tags: string[];
  graph: WorkflowGraph;
  is_public: boolean;
  created_at: string;
  updated_at: string;
}

export interface CloneTemplateRequest {
  name?: string;
  description?: string;
}

// --- routing stats (Milestone 15) ---

export interface RoutingStat {
  id: string;
  workflow_id: string | null;
  workflow_version_id: string | null;
  node_id: string | null;
  model_name: string;
  route_key: string;
  policy?: string;
  pulls: number;
  total_reward: number;
  average_reward: number;
  total_latency_ms: number;
  average_latency_ms: number;
  total_cost_usd: number;
  average_cost_usd: number;
  total_quality_score: number;
  average_quality_score: number;
  pending?: number;
  failures?: number;
  unavailable?: number;
  created_at: string;
  updated_at: string;
}

// --- operations (observability) ---

export interface OpsOverview {
  window_hours: number;
  queue: {
    runs: { queued: number; running: number; needs_reconciliation: number };
    capacity: {
      max_inflight_runs: number;
      max_active_runs_per_workflow: number;
      active: number;
      saturation: number | null;
    };
    stream: {
      key: string;
      length: number;
      pending?: number;
      lag?: number | null;
      consumers?: number;
      dead_letter_length?: number;
    } | null;
  } | null; // platform-wide: admins only (null for other users)
  workers: {
    worker_id: string;
    seconds_since_seen: number;
    max_runs: number;
    stats?: Record<string, number>;
  }[] | null; // admins only
  runs: {
    total: number;
    completed: number;
    failed: number;
    cancelled: number;
    dead_lettered: number;
    needs_reconciliation: number;
    active: number;
    recovered: number;
    budget_exceeded: number;
    e2e_p50_ms: number | null;
    e2e_p95_ms: number | null;
    queue_wait_p95_ms: number | null;
  };
  trend: { hour: string; completed: number; not_completed: number }[];
  providers: { model: string; calls: number; avg_ms: number; p95_ms: number; tokens: number }[];
  provider_source: string;
  routing: {
    route_key: string;
    model: string;
    policy?: string;
    pulls: number;
    pending?: number;
    avg_reward: number;
    avg_quality: number;
  }[];
}

// --- model catalog (Phase 34, GET /models) ---

export interface ModelProviderInfo {
  name: string;
  kind: "local" | "remote" | "builtin";
  configured: boolean;
  /** null: not probed (remote providers would be a paid call). */
  available: boolean | null;
  detail: string;
  models: string[];
}

export interface ModelCatalog {
  provider_mode: string;
  routing_policy: string;
  ucb_exploration_weight: number;
  roles: Record<"cheap" | "strong" | "eval" | "judge", string | null>;
  role_status: Record<"cheap" | "strong" | "eval" | "judge", string | null>;
  providers: ModelProviderInfo[];
}
