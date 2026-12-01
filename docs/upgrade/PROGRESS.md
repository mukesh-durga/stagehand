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
| 4 | Parallel DAG, scheduling, backpressure | pending | |
| 5 | Benchmarks & fault injection | pending | |
| 6 | Real local LLM inference, routing, evals | pending | |
| 7 | Security, multi-tenancy, API hardening | pending | |
| 8 | Conditional router node | pending | |
| 9 | Observability | pending | |
| 10 | DB / API / frontend performance review | pending | |
| 11 | Integration tests, CI, release readiness | pending | |
| 12 | Reference demo workflows | pending | |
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
- D13. PROCESS: python patch scripts must assert anchors are unique/non-empty
  (an empty slice once corrupted NodeConfigPanel.tsx; restored from git).
- D11. Test infra: tests/test_durable.py uses real Redis + committed rows with
  per-test stream keys and cleanup; `faults.arm(point, skip=n)`.

## Next task

Phase 4: parallel DAG scheduler (ready-set, bounded per-run + global concurrency,
fail-fast cancellation, deadlines), DB access through RunStore lock (D8),
thread-safe emitter (seq numbers), admission control (PG advisory lock, 429 +
Retry-After), provider semaphores + rate-limit handling (retry_after), cancel
endpoint, worker multi-run concurrency, frontend multi-active nodes + statuses
(needs_reconciliation in BuilderPage live status), timing benchmark seq vs par.
