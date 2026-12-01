# Runtime Upgrade — Progress Tracker

Persistent tracker for the 13-phase "Engineering and Production Readiness Upgrade"
(approved 2026-12-01). After any context compaction, resume from **Next task**.

Branch: `runtime-hardening` (from `main` @ 591f9d1). Do not push or merge.

## Ground rules (from the approval)

- No paid services/API keys; local models via Ollama. Keep OpenAI provider optional.
- Keep the custom engine. No fabricated numbers. Don't weaken tests.
- Per phase: tests → fix regressions → docs → scoped commit → next phase.
- Stop only for destructive ops, credentials, paid resources, irreversible actions.

## Environment notes

- Stagehand Postgres now runs on **host port 5435** (`.env` POSTGRES_PORT changed
  5433→5435 because another local project, veylattice, occupies 5433/5434).
  Original `.env` backed up in the session scratchpad. Redis 6379, ClickHouse 8123.
- Hardware: Apple M3 Pro, 11 CPU cores, 18 GB RAM, macOS 26.5.1. No GPU assumptions.
- Ollama: not installed at start (Homebrew available).

## Baseline (before any change, 2026-12-01)

| Suite | Result |
|---|---|
| API (`apps/api`, pytest) | 112 passed, 0 failed (1 deprecation warning) |
| Worker (`apps/worker`, pytest) | 72 passed, 0 failed |
| Web (`npm run build` = tsc + vite) | builds OK; no frontend test runner exists |
| CI | none (`.github/` absent) |

Pre-existing failures: none once Postgres is reachable. (Before the port fix, all
DB tests errored with "password authentication failed" — environment, not code.)

## Pre-existing defects found during inspection

1. `RetryManager._call_with_timeout` used `with ThreadPoolExecutor(...)`; `__exit__`
   waits for the call, so timeouts never returned early. (Fix in Phase 1.)
2. `max_cost_usd` resolved but never enforced. (Phase 1.)
3. BLPOP consumption loses the in-flight job on worker crash. (Phase 2.)
4. No API route requires auth; workflows have no owner. (Phase 7.)
5. Router node is a pass-through placeholder. (Phase 8.)
6. `llm_as_judge` is a fixed mock. (Phase 6.)
7. Worker never writes run token/cost totals to `workflow_runs`. (Phase 1.)

## Phase status

| # | Phase | Status | Commit |
|---|---|---|---|
| — | Preserve uncommitted routing benchmark | done | 98b9f41 |
| 1 | Budget enforcement & resource governance | done (API 120, worker 95 tests pass) | see git log |
| 2 | Durable execution (Streams, leases, checkpoints) | done (API 123, worker 114) | see git log |
| 3 | Idempotent tools & safe recovery | done (API 128, worker 130) | see git log |
| 4 | Parallel DAG, scheduling, backpressure | done (API 136, worker 145) | see git log |
| 5 | Benchmarks & fault injection | done (results in docs/experiments.md) | see git log |
| 6 | Real local LLM inference, routing, evals | done (API 144, worker 166) | see git log |
| 7 | Security, multi-tenancy, API hardening | done (API 174, worker 170) | see git log |
| 8 | Conditional router node | done (API 217, worker 217) | see git log |
| 9 | Observability | done (API 222, worker 224) | see git log |
| 10 | DB / API / frontend performance review | done (API 223, worker 227) | see git log |
| 11 | Integration tests, CI, release readiness | done (API 225, worker 231, web 7) | see git log |
| 12 | Reference demo workflows | done (API 226, worker 233) | see git log |
| 13 | Architecture docs & final review | pending | |

## Architecture decisions (append as made)

- D1. Budget ledger is thread-safe from Phase 1 (lock-guarded reservations) so
  Phase 4 parallelism plugs in without redesign.
- D2. Migrations stay owned by `apps/api/alembic`; worker mirrors ORM models.
- D3. Reserve worst case (est. input @3 chars/token + max_tokens) → reconcile.
  Timeouts keep the reservation (provider may bill); provider errors release.
  `model_called` emitted only after admission. Budget refusal non-retryable.
- D4. Mock provider now has *simulated* prices (mock-cheap/strong mirror
  gpt-4o-mini/gpt-4o list prices) so budgets are testable; cost_source="simulated".
- D5. OpenAI gpt-4o price corrected to $2.50/$10 per 1M (was $5/$15).
- D6. Migration 0011: workflow_runs.run_config_json, budget_json, termination_reason.
  API persists resolved run config at creation (needed for Phase 2 recovery).
- D7. Phase 2: Redis Stream `stream:workflow_runs`, group `stagehand-workers`, DLQ
  `<stream>:dlq`. Runs table = outbox (`dispatched_at`), sweeper in every worker
  (Redis SET NX lock). Lease acquire = conditional UPDATE (+fencing_token,
  +attempt_count); fenced writes = SELECT ... FOR UPDATE on (owner, token).
  `clock_timestamp()` for lease time. Migration 0012: lease cols + node_executions.
- D8. RunStore uses ONE session guarded by an RLock. Phase 4 must route all
  node-thread DB access (UCB reads, version load, usage) through that lock.
- D9. Metering releases reservations only on `Exception`, not BaseException, so
  simulated/real process death leaves the persisted reservation for recovery.
- D10. Orphan recovery only for runs with attempt_count > 0 (legacy stuck runs
  left for operators).
- D12. Phase 3: tool metadata (schemas, side_effect, idempotency
  natural/transactional/key/none, reconciliation not_needed/lookup/manual, error
  classes). Receipt guard in worker/tools/receipts.py; key = stagehand:run:node:idx.
  Transactional = effect+receipt+fence in one tx (RunStore.run_fenced). External
  none-class unknown outcome -> run status needs_reconciliation (acked), resolve +
  resume API. Permanent tool errors no longer retried (2 tests updated to assert
  the stricter behavior + new transient-retry test). Catalog infra/tool_catalog.json
  generated from registry (drift test). Migration 0013: tool_receipts, mock_tickets,
  mock_notifications.
- D14. Phase 4: ready-set scheduler on bounded ThreadPool (per-run
  max_concurrency default 4), process _NODE_SLOTS semaphore, provider slots +
  429 cooldown (worker/ai/limits.py), RetryBudget per run, cancel_event checked
  before model/tool/side-effect calls, fail-fast with deadline-capped grace,
  cancel via cancel_requested_at (migration 0014), admission control with
  pg_advisory_xact_lock -> 429 + Retry-After, GET /ops/queue, worker
  worker_max_concurrent_runs pool. Emitter lock + metadata.seq.
- GAP (fixed in Phase 9): worker now has a Postgres trace sink.
- D15. Phase 5: benchmarks/infra_bench.py (real worker subprocesses, mock
  latency via MOCK_* settings, legacy 591f9d1 baseline via git archive +
  legacy_worker.py), admission_bench.py (real uvicorn). Findings: durable runtime
  ~10-13% slower than legacy steady state; sync ClickHouse insert -23% thr
  (both Phase 10 targets). INCIDENT: during `docker pause stagehand-postgres`
  the Colima VM restarted, stopping ALL containers incl. user's veylattice
  project (they came back via restart policies). Container-pause scenarios now
  opt-in. Harness writes results after every scenario.
- Ollama 0.40.18 installed via brew; `ollama serve` runs as a session background
  process (not a login service). Models: qwen2.5:0.5b (cheap), qwen2.5:3b
  (strong), llama3.2:3b (judge), all Q4_K_M.
- D16. Phase 6: Ollama provider; evals/ (202-task dataset, stratified 60/40,
  deterministic scorers, run_models -> outcomes jsonl, routing_experiment
  offline replay w/ production compute_ucb_score, online_validation real loop).
  API: new evaluators (normalized_match, classification, field_accuracy), real
  local judge (409 if JUDGE_MODEL unset; greedy + T0.7 samples), reward
  normalized (latency/8000ms, tokens/1000 for $0 runs), router updated only on
  first QUALITY eval (missing feedback != neutral). Results: UCB1 96.3% of
  strong quality at -20.5% latency (heldout n=80). Found+fixed classification
  underscore-normalization bug via online validation. D-UCB(0.99) not better on
  short real streams; better only after long stable histories (synthetic test).
- D17. Phase 7: workflows.owner_id (mig 0015); app/api/authz.py (404 for foreign);
  all routes take CurrentUser; tests: `client` fixture authenticated (test_user,
  db_session.info["test_user_id"] for helpers), `anon_client` for anonymous;
  RATE_LIMIT_ENABLED=false in tests by default. WS token via subprotocol.
  core/hardening.py: rate limits (fail-open), body limit, request id, safe 500.
  JWT iss/exp/iat/sub required (old tokens invalid -> re-login). Worker:
  security/redaction.py for traces + provider scrubbing; tool input 16KB cap.
  Deps upgraded (PyJWT>=2.15 etc.; react-router-dom 7.18.7 build-verified only).
- D18. Phase 8: router config {branches[{id,label,condition}], default, mode};
  edges.sourceHandle (API schema field). Conditions = JSON DSL
  (worker/engine/conditions.py, copied to api/app/services/conditions.py; both
  tested vs infra/condition_vectors.json). Scheduler: edge_active per
  (src,tgt,handle), skip propagation, active-only fan-in, routers transparent,
  skipped checkpoints (RunStore.node_skipped), events branch_selected/node_skipped,
  diff shows skipped. Routers without branches = pass-through (back-compat).
- D19. Phase 9: prometheus_client; API MetricsMiddleware (route templates) +
  scrape-time StateCollector; /metrics (METRICS_TOKEN; 404 in prod w/o token);
  worker/metrics.py observe_event from TraceEmitter; trace_sinks.py
  BatchingWriter (ClickHouseSink/PostgresSink; terminal flush; PG ON CONFLICT);
  live Redis list TTL 24h after terminal; worker registry stagehand:workers:<id>;
  /ops/workers, /ops/overview (owner-scoped); trace order (ts, seq) + dedupe;
  WS ?after=n + client reconnect/backoff; Ops page; runbooks.md.
  Flake fixed: rate-limit test now pins hardening._now.
- D20. Phase 10: query_plans.py (seed 50k runs, EXPLAIN ANALYZE, cleanup);
  mig 0016 composite indexes (runs wf+created, trace_pg wf+type+ts, usage wf+type)
  replacing single-col ones + drop usage event_type idx; analytics windows use
  now() not clock_timestamp() (volatile blocks index range scans); workflow list
  N+1 fixed + SQL pagination; /runs limit+before cursor; trace limit +
  X-Trace-Truncated; DB pool settings; safe_trim stream retention in sweeper;
  input/output steps not checkpointed (1-worker overhead 15%->9.5%); budget
  settle coalesced into checkpoint txn (no measurable gain - reported).
- D21. Phase 11: .github/workflows/ci.yml (api w/ PG+Redis+ClickHouse services,
  worker w/ CLICKHOUSE_ENABLED=false, web vitest+build, security audits, docker
  build + in-image catalog check); scripts/ci_local.sh mirrors it (all green
  locally; NOT run on GitHub). Migration round-trip test on scratch DB. Vitest
  2.1.9. Worker Settings timing validation. Compose app profile (api/worker,
  depends_on healthy, limits, stop_grace_period). Fixed: worker image crash
  (config parents[3]), API image missing tool catalog (moved to
  apps/api/app/data/tool_catalog.json), ClickHouse healthcheck (127.0.0.1).
- D22. Phase 12: api/app/services/reference_workflows.py (3 templates; seed now
  refreshes changed templates). demos/run_reference_workflows.py (real API +
  workers; A/B Ollama, C mock+SIGKILL; --only; merges results). New read-only
  tool field_grounding (+ nested template rendering). Findings: A cold-start
  queue acc 4/8, 0 dup tickets; B schema check missed invented values -> grounding
  -> 3B also invents -> re-check + human review => 6/6, 0 invented passed on;
  C attempt 2, 1 ticket, only in-flight step re-run. docs/workflows/*.md.
- D13. PROCESS: python patch scripts must assert anchors are unique/non-empty
  (an empty slice once corrupted NodeConfigPanel.tsx; restored from git).
- D11. Test infra: tests/test_durable.py uses real Redis + committed rows with
  per-test stream keys and cleanup; `faults.arm(point, skip=n)`.

## Next task

Phase 13: README rewrite (problem, architecture, features w/ links, quickstart,
results summary, limitations) + docs/architecture.md with 7 mermaid diagrams
(system, execution lifecycle, failure/recovery, idempotency/reconciliation,
parallel DAG scheduling, routing feedback loop, trace ingestion) + decisions &
trade-offs + implemented vs validated vs simulated vs future vs unsupported.
Then final review + FINAL REPORT to user (implementation summary per phase w/
commits, test report baseline 112/72 -> final, benchmark report, security,
weaknesses by severity, resume outcomes, repo status). Mention: .env port change,
Ollama serve still running (session), veylattice incident.
