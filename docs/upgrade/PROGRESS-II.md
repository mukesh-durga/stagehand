# Enhancement Program II — Progress Tracker

Persistent tracker for Phases 14–26 (approved 2026-12-01). After any context
compaction, resume from **Next task**. Program I tracker: [PROGRESS.md](PROGRESS.md).

Branch: `enhancement-ii`, created from `runtime-hardening` @ 7c02f14 (14 commits
ahead of `main`, clean tree verified). Do not push or merge.

## Ground rules

- No paid services, no commercial API keys, no public deploy. Local Ollama only.
- No fabricated results; don't weaken tests; regressions reported like gains.
- One scoped commit per phase; proceed without approval between phases.
- Stop only for destructive ops, credentials, paid resources, irreversible actions.
- **Host safety (after the Program I Colima incident):** never restart Colima,
  Docker, shared databases or non-Stagehand containers. No `docker pause` / stop
  of anything not listed below. Interruption tests use Stagehand-only resources
  or in-process fault injection, and are opt-in.

## Resource inventory (2026-12-01, before Phase 14)

Stagehand-owned (may be used / restarted by Stagehand tests if necessary):

| Kind | Name | Host port |
|---|---|---|
| container | `stagehand-postgres` | 5435 |
| container | `stagehand-redis` | 6379 |
| container | `stagehand-clickhouse` | 8123, 9000 |
| volumes | `stagehand_pgdata`, `stagehand_redis-data`, `stagehand_clickhouse-data` | |
| network | `stagehand_default` | |
| process | `ollama serve` (session background task) | 11434 |

NOT Stagehand — never touch: all `veylattice*` and `onboard*` containers,
volumes and networks. `onboard-api-1` holds host port **8000**, so Stagehand
API processes in benchmarks/E2E must use another port (default here: 8010+).

Models present (no new downloads planned): qwen2.5:0.5b, qwen2.5:3b, llama3.2:3b.
Disk free at start: 108 GiB.

## Phase status

| # | Phase | Status | Commit |
|---|---|---|---|
| 14 | Independent implementation audit | done (API 234, worker 236, web 7) | see git log |
| 15 | Distributed correctness & advanced fault injection | done (API 236, worker 258) | see git log |
| 16 | Dynamic agent execution & tool calling | done (API 243, worker 268, web 10) | see git log |
| 17 | Cancellation-aware provider execution | done (API 243, worker 278, web 10) | see git log |
| 18 | Live adaptive routing & nonstationary learning | done (API 254, worker 306, web 11) | see git log |
| 19 | Evaluation framework expansion | done (API 257, worker 321, web 11) | see git log |
| 20 | Auth, sessions, tenant isolation | done (API 294, worker 323, web 20; one unreproduced worker failure in 8 runs under host load, name not captured) | see git log |
| 21 | Durability overhead & DB performance | done (worker 332, API 294, web 20; one loaded run (221 s) showed 3 unnamed setup errors, then 3 clean runs) | see git log |
| 22 | Reliable event delivery & frontend UX | done (API 304, worker 332 (worker code unchanged), web 49) | see git log |
| 23 | Browser E2E tests | done (API 305, worker 333, web 51 unit + 13 browser (+1 optional real-model)) | see git log |
| 24 | Scalability & sustained reliability | done (API 305, worker 344, web 51) | see git log |
| 25 | Integration boundaries (connectors) | done (API 316, worker 398 + 1 opt-in, web 51) | see git log |
| 26 | Release candidate validation | done (API 317, worker 401 + 1 opt-in, web 51 + 13 browser; clean install, two upgrade paths, container smoke, soak smoke) | see git log |

## Decisions (append as made)

- E1. Claude Code auto-compaction override set to 50% via
  `.claude/settings.local.json` (excluded through `.git/info/exclude`, not committed).

- E2. Phase 14 audit: three independent cold reviewers (DX, tools/evals, security)
  + own review of traces/WS. Findings in docs/audit/IMPLEMENTATION_AUDIT.md with
  IDs (A-DX-*, A-TL-*, A-EV-*, A-SEC-*, A-API-*, A-TR-*) and owning phase.
  Fixed now (each with a fail-before test): A-SEC-1 rate-limit bypass, A-API-1 WS
  pins DB conn, A-API-2 WS never ends, A-SEC-5 health leak, A-SEC-7 resume
  admission, A-SEC-8 over-redaction, A-TL-1 effect recorded as no-effect, A-TL-3
  handle-less router edge, A-TL-5 resolve while running, A-TR-1 run_cancelled.
  Rule: "reported" findings must be reproduced by a failing test before fixing.

- E3. Phase 15: RunStore._tx rolls back on any error; DB errors classified
  (connectivity -> outcome "store_unavailable", message left pending + lease
  handed off; deterministic -> run fails cleanly); Worker.handle never lets an
  exception kill the process. Budget persisted via ledger read under the store
  lock (save_budget / node_finished(ledger=)). Poison = run attempt_count >
  max_deliveries (dead-letter after acquire, fenced, terminal event); duplicate
  of live/finished run acked. Lease.halt = context.cancel_event (heartbeat sets
  on cancel or loss); scheduler polls every 1 s. Renew SQL refuses expired
  leases. Emitter drops events after known lease loss; events carry
  fencing_token. RunStore.close() after execution. lock_timeout 10 s (worker
  engine connect_args). Usage written in terminal tx (savepoint) incl. reused
  checkpoints. NUL chars cleaned before DB writes. Hypothesis added (worker dev
  dep) for LedgerMachine + OwnershipMachine (real PG; mutation-checked).
  docs/runtime-guarantees.md = invariants I1-I21 + boundaries.

- E4. Phase 16: agent `executionMode: tools` = bounded loop in
  worker/engine/agent_loop.py. Native tool calling (Ollama `tools`, probed:
  qwen2.5 0.5b/3b and llama3.2:3b all emit `tool_calls`) with a validated
  structured-JSON fallback (`toolCallMode`). Allowlist fixed at save time,
  schema-validated args, rejections traced (`tool_request_rejected`), repeated
  out-of-policy requests -> `agent_policy_violation`; limits -> `onLimit`.
  Durability: decision (with call_index) checkpointed before tools run,
  observation after each call (fenced `save_node_progress`); recovery resumes,
  side effects dedupe via receipt (run, node, call_index). Two read-only local
  tools added (kb_search, order_lookup). Probe evals/agent_probe.py (8 tasks x
  2 modes x 3 models, real Ollama) -> evals/results/agent_probe.json and
  docs/agents.md. The probe's first run exposed weak kb_search ranking (plain
  overlap); switched to IDF weighting with a regression test and re-ran.
  Hypothesis example DB had been committed in Phase 15: untracked + ignored.

- E5. Phase 17: per-attempt CallScope (thread-local) with aborters; RetryManager
  aborts on cancel_event (user cancel or lease loss) or deadline, grace 0.5 s,
  interruptible backoff, never retries aborted/cancelled attempts. Ollama
  transport on http.client; aborter = socket shutdown; measured that Ollama
  stops generating on disconnect (cancel_bench, 9 reps). Aborted calls charged
  full reservation. Policy: model calls aborted; side-effect tools never
  interrupted (outcome must be recorded); transactional effects run inline,
  bounded by Postgres statement_timeout (A-TL-4 fixed). Sibling model calls are
  now aborted when a branch fails (scheduler test updated, assertions
  strengthened). Host overload pause: stopped only stagehand-clickhouse
  (restarted 2026-12-02 once load was ~4); this session's Ollama models were
  unloaded while another project's eval shared the server. Invariants I24-I25.

- E6. Phase 18: routing state = append-only `routing_decisions` log (unique
  run,node), not counters; stats per (route_key, policy) computed from it
  (all / sliding window / discounted views via one shared `aggregate`). Reward
  per step with fixed refs (worker + API copies pinned by
  infra/reward_vectors.json). Failure = reward 0 at once (credited to the routed
  model even if a fallback answered); unavailable/aborted = no reward;
  unavailable models skipped for a cooldown (global per model). Pending
  decisions count in the exploration bonus (delayed feedback, cold bursts).
  Default exploration 1.0 -> 0.5 (simulation, all scenarios; confirmed on the
  replay tuning split). UCB1 stays the default; sliding window documented for
  shifting workloads. No algorithms beyond the five required. Evidence kept in
  three labelled kinds: simulated / offline replay / online (real Ollama).

- E7. Phase 19: splits tuning/dev/heldout/adversarial with a `tasks_for(purpose)`
  guard (raises SplitLeakError); routing dataset's held-out 82 unchanged.
  Suite of 63 deterministic tasks through the real engine (3 local models x
  structured/native). Three scorer defects found and fixed, with rows rescored
  without new model calls: (1) the JSON scorer only checked keys without
  jsonschema (0 published scores changed); (2) the unsupported-number
  evidence lacked tool outputs; (3) empty/markup answers counted as completed.
  The abstention phrase list was widened after reading answers, so the
  unauthorized-tool numbers are from a hand review (one annotator, not blind)
  instead. Finding: small models falsely claimed unauthorized actions in 5/36
  runs. An output-claim check was NOT implemented (documented limitation).
  Judge: the 0.14 is range restriction (constructed-order r 0.59/0.62); the
  two-sample spread never varied (0/192). API evaluators keyword_coverage,
  tool_sequence, grounding close the A-EV-5 scorer gap.

- E8. Phase 20: access JWT 15 min in memory, bound to an `auth_sessions` row
  checked per request (revocation immediate; WS re-checks every 30 s).
  Rotating opaque refresh token (SHA-256 stored), HttpOnly cookie `Path=/auth`.
  Replay after 10 s grace revokes the session; within grace 409, no tokens.
  CSRF = HMAC(session id) in `X-CSRF-Token` + Origin check, only on the two
  cookie endpoints (all others are bearer). Roles user/admin from the DB, set
  only by `python -m app.cli`; admins are not tenant superusers. Limiter: auth,
  refresh fail closed (503); others open. Trace metadata allowlist
  `infra/trace_fields.json` (API copy pinned; worker session fails on
  unclassified keys); worker ids opaque for owners. Log-record scrubbing in
  API + worker. Found and fixed: refresh read the clock before taking the lock
  (flaky 8-way race test exposed it); ops overview read the routing table
  Phase 18 stopped writing. Local `.env` keeps JWT_EXPIRES_MINUTES=1440 (not
  changed; reported). Dev DB: removed 3 throwaway `e2e-*@example.com` users
  (1 from this phase's live check, 2 from earlier manual checks).

- E9. Phase 21: profiled before changing (in-process profiler vs bare
  orchestrator; HEAD worktree interleaved). Overhead was round trips, not CPU
  (serialization < 1 ms/run). Changes: async bounded ordered LivePublisher;
  fence folded into budget UPDATEs; cancel flag read by every fence + atomic
  check in node_started (scheduler skips its SELECT after a fenced write);
  get_run single query; no step-row lookup on attempt 1 (unique constraint
  guards); multi-row PG trace insert. Not done: merging step start with first
  reservation (changes recovery view; ~3%); synchronous_commit stays on.
  Result: durable overhead vs legacy (median of 9) 1w 16.4% -> 8.9%, 4w
  13.7% -> 6.4%; PG fallback per-run -12.6% (profile). Host stalls (one froze
  all workers 5 min) hit both trees; medians used. Found: concurrent test
  suites on one DB interfere (sweeper tests pick up other suites' runs) --
  explains the Phase 20 flake hunt failures; documented in README. My own
  profiler bug (pipeline hook) once hid Redis work; caught via publisher
  failure counters, fixed, all "after" numbers re-measured.

- E10. Phase 22:
  - **Delivery contract:**
    - each live event carries `stream_offset`;
    - reconnect with `after` + `last_event_id`;
    - the server detects a recreated list (shorter, or a different anchor
      element) and sends `stream_reset`;
    - the client de-duplicates by `event_id`;
    - the run page backfills from the trace store when the stream stops,
      pauses or resets;
    - per-attempt `seq` holes are reported, never hidden.
  - **Reconciliation (A-TR-4):** `paused` + `resume()`; replay streams past an
    old pause.
  - **Trace API:** `offset`/`limit` + `X-Trace-Total` (exposed via CORS).
  - **Web:**
    - pure trace model (`runTrace.ts`: log, node state, summary, "why"
      explanations);
    - `RunTraceFeed` applies events once per frame;
    - run page streams live: what-happened card, execution summary, node
      lanes, node detail (routing, branch conditions, agent steps, tool
      calls), paged/filterable timeline, stream status pill;
    - builder: per-frame canvas updates, taken/not-taken branch edges.
  - **Scale audit (`apps/web/scripts/trace-scale.tsx`):**
    - paged timeline 3 ms vs 248 ms / 1.3 s for "show all" (20k / 100k
      events);
    - builder renders: one per frame instead of one per message;
    - builder JS cost per update is higher (it folds more events); reported,
      not hidden.
  - **E2E on the local stack:**
    - drop → resume: contiguous, no duplicates;
    - stored pages match the live ids;
    - a recreated list yields `stream_reset`;
    - a real reconciliation pause → resolve → resume continued at the next
      offset with 0 duplicates;
    - invoice workflow peaked at 3 parallel nodes.
  - **Found and fixed:**
    - the receipts API leaked raw worker ids to owners (A-SEC-11);
    - my own reducer let `node_failed` overwrite "needs reconciliation" (the
      engine emits both).
  - **Found, not fixed (environment):**
    - `stagehand-clickhouse` restarts often (RestartCount 23);
    - its error log shows `system.metric_log` background merges hitting the
      2.55 GiB memory cap. That is ClickHouse's own telemetry table, not
      Stagehand data (`trace_events`: 2 parts, 9k rows);
    - the 11:46 restart cause is not in the logs;
    - candidate for Phase 24/26: disable or TTL `metric_log` in
      `infra/clickhouse` config.
  - **Not verified:** browser layout and paint. Visual checks come with
    Phase 23 (Playwright).
  - **Cleanup:**
    - deleted 4 throwaway `e2e22-*@example.com` users (cascade to their
      workflows and runs);
    - stopped my API (8011) and worker processes.

- E11. Phase 23:
  - **Tooling:** Playwright 1.52.0 (devDependency) driving the installed
    Chrome. No browser download; CI installs Chromium.
  - **Isolated stack** (`e2e/stack.ts`):
    - database `stagehand_e2e` (guarded drop/create) and Redis DB 13
      (guarded flush);
    - API on 8012, Vite on 5174;
    - Postgres trace sink, mock provider, 4 s leases;
    - every spawned PID tracked and killed in teardown.
  - **Scenarios:** 13 tests cover all 22 listed scenarios; one optional
    real-model test (`E2E_REAL_MODEL`, passed with `qwen2.5:0.5b`, no
    download).
    - Recovery uses a real `os._exit(137)` worker death
      (`STAGEHAND_FAULTS`).
    - Admin access uses the real operator CLI.
  - **Stability:**
    - full suite 2× green (about 56 s each);
    - timing-sensitive specs 5× each, 30 of 30;
    - smoke subset 6 tests, 50 s;
    - no fixed sleeps (attributes, process exits, log lines, readiness
      URLs).
  - **CI:** `e2e-smoke` job with failure artifacts. Written, not run on
    GitHub (needs a push). `npm test` scoped to `src` (Vitest otherwise picks
    up the Playwright specs). `typecheck:e2e`.
  - **Engine:** `mockDelayMs` per agent (mock only).
  - **Defects found by the browser tests and fixed:**
    - A-TL-9: "It happened" made the resumed run fail; the API now validates
      the observed result (422) and the UI collects it;
    - A-FE-1: dead node "Max cost" field, replaced by a run cost limit;
    - A-FE-2: "Run eval" always needed `JUDGE_MODEL`, with the reason hidden;
    - A-FE-3: sign-out landed on `/signin`;
    - A-FE-4: config labels not associated with their inputs.
  - **Open (cosmetic):** A-FE-5.
  - **Added dev dependencies:**
    - `@playwright/test` 1.52.0 and `@types/node` 20.17.10.
    - `npm audit` lists dev-dependency advisories. Checked: none are in
      production dependencies, and the CI security job audits `--omit=dev`.

- E12. Phase 24:
  - **Harness:** `apps/worker/benchmarks/soak.py`. Open-loop Poisson arrivals
    through the real API; 6 workflow classes; worker SIGKILL + restart,
    duplicate XADD, cancellation, provider-stall window; 1 Hz sampler
    (queue, run states, Postgres waits by statement, Redis, process CPU/RSS).
    10 tests (`test_soak_harness.py`: workloads validate, statistics).
  - **Isolation decision:** the Colima VM has 2 vCPUs / 3 GiB shared with ~17
    other containers, so load Postgres ran as a throwaway **native PG 14**
    cluster (`initdb` in the scratchpad, 127.0.0.1:5499), removed afterwards.
    Redis DB 12 (guarded flush, emptied afterwards), API on 8013. The user's
    own Postgres on 5432 and all other containers untouched.
  - **Saturation:**
    - short runs, 1 API: knee ~155 runs/s (API process CPU-bound);
    - 2 APIs: ~180, then *degrading* to 146 at 260 offered. Attributed by
      wait-event sampling to the global admission advisory lock (4,533
      session-samples vs < 10 for everything else);
    - mixed workload: ~30 runs/s, bound by 16 run slots (CPU ≤ 32%).
  - **Changes:**
    - A-SC-2: admission's three counts in one statement (lock stays a
      separate statement for snapshot correctness). A/B ×2 at 240/s:
      181.5/184.5 → 201.7/214.0 runs/s. Mitigation, not removal.
    - A-SC-1: live lists kept a 24 h TTL → Redis grew 33 → 176 MB in the
      10-min run (~20 GB steady state at 17/s on an unbounded Redis).
      `LIVE_EVENTS_TTL_SECONDS`, default 900; verified with a 60 s TTL under
      load; regression test.
  - **Sustained 10 min at 17/s:** 10,422 runs, 100% completed, queue wait p99
    45 ms, worker RSS flat, Jain 0.999, 0 deadlocks.
  - **Faults 5 min:** 9 kills, 525 duplicates, 241 cancels, a 60 s stall;
    5,125/5,125 terminal, 0 stuck, recovery p50 5.7 s (lease 6 s), exactly one
    ticket per completed side-effect run.
  - **Backpressure:** in-flight capped at 60, 497 refusals at 2× capacity,
    queue wait bounded (p99 7.1 s), recovered in ~15 s.
  - **Parallel:** 60 runs/s × 6-way fan-out without saturation.
  - **Open:** A-SC-3 (FIFO head-of-line blocking across classes; design
    choice); A-SC-4 (ClickHouse `metric_log` restarts, RestartCount 24, the
    restart fell inside the 200 runs/s sweep; ClickHouse carried no load;
    → Phase 26).
  - **Observed once:** `test_other_users_resources_are_not_found` failed in
    1 of 9 consecutive API runs (message truncated, not reproduced in 8
    further runs).

- E13. Phase 25:
  - **Design:**
    - connectors (`system@major`, contract `stagehand.connector/v1`) and
      operator-owned connections (`INTEGRATIONS_FILE`);
    - each operation is a normal tool `<connection>__<operation>`, so the
      engine, receipts, retries, allowlist and traces are unchanged;
    - provider registry + `STAGEHAND_PLUGINS` (`register(api)`), provider
      contract `stagehand.provider/v1`.
  - **Engine changes (generic, once):**
    - attempt deadlines in the receipt guard;
    - an account check in `run_tool_call`.
  - **A-TL-7 fixed:**
    - lookups wait for the previous attempt's deadline + skew; targets must
      enforce `X-Request-Deadline`;
    - reproduced without the fix (2 documents), 1 document with it.
    - **Cost:** a lookup-class retry after an ambiguous failure waits about
      timeout + 1 s.
  - **HTTP client:**
    - standard library only, no retries (one retry layer);
    - failures are classified by "may it have been applied", each checked
      against the target's real state.
  - **Authentication boundaries:**
    - secrets come from environment variables (incl. `.env`), never from
      inputs, traces or the catalog;
    - egress allowlist (https outside loopback, no redirects);
    - `allowed_owners` per connection, enforced by the API at save time and
      by the worker before every call.
  - **Webhooks (inbound):**
    - HMAC-signed, no stored secret, 300 s tolerance;
    - delivery row and run in one transaction → one run per event;
    - 429 not consumed; migration `0019_webhooks` (additive).
  - **Mock enterprise systems** (stdlib, `demos/mock_enterprise`): helpdesk
    (Idempotency-Key, per-tenant priority schemes), docstore (no keys,
    lookup by external_ref), knowledge (BM25), with scripted faults and
    signed webhooks.
  - **Example provider plugin** (OpenAI-compatible) passed its contract
    against real local Ollama (`qwen2.5:0.5b`, opt-in test).
  - **Real-process demo** (`demos/enterprise_demo.py`, isolated DB
    `stagehand_demo` dropped afterwards, Redis DB 11 flushed):
    - one agent design adapted to two customers by configuration
      (P2/ACME-SUP vs high/OPS);
    - lost responses on key and lookup classes → no duplicates;
    - webhook → run; redelivery → same run.
  - **Bugs found and fixed while building:**
    - plugin pricing depended on registration order;
    - `.env` values were invisible to integrations;
    - relaxing `MODEL_PROVIDER` validation broke an existing fail-fast test;
      restored it instead of changing the test.
  - **Migration applied** to Stagehand's own dev DB (`stagehand`, 0018 →
    0019; additive).
  - **Limitations:** mock targets only; plugins are trusted; no circuit
    breaker; no outbound webhooks.

- E14. Phase 26 (release candidate):
  - **New checks, all with isolated resources:**
    - `scripts/clean_install_check.sh`: fresh copy, new venvs, `.env` from
      `.env.example`, DB `stagehand_clean_check`, Redis DB 9;
    - `scripts/upgrade_check.py`: `git archive` of the old ref,
      `stagehand_upgrade_check`, Redis DB 10;
    - a container smoke (scratchpad script): `stagehand-rc-*` containers,
      DB `stagehand_container_check`, Redis DB 11, ClickHouse DB
      `stagehand_rc_check`.

    Each check removed its resources afterwards.
  - **Found and fixed:**
    - A-RC-1: a heartbeat tick after `finish()` suppressed `run_completed`;
    - A-RC-2: blank template values stopped both services from starting;
    - A-RC-3: unpinned ruff;
    - S-SEC-1: CI pip cache path and branch trigger.

    Each has a reproducing test or a validated config.
  - **Documented:**
    - A-RC-4: the legacy-list redispatch delay;
    - S-SEC-2: the migration risks, in `docs/release/MIGRATION.md`.
  - **A-SC-4 mitigated:**
    - `infra/clickhouse/config.d/system-logs.xml` disables the five system
      logs named in the out-of-memory errors;
    - `stagehand-clickhouse` was recreated alone (`--no-deps`), with the data
      volume kept;
    - no new rows were written to the disabled logs;
    - long-run stability is not demonstrated.
  - **Machine actions:**
    - `stagehand-clickhouse` was stopped twice during image builds,
      restarted, and recreated once;
    - no other container was touched. The `onboard` containers were
      recreated at 11:49 UTC by something outside this session
      (RestartCount 0).
  - **Not done (needs authorization):** push, GitHub Actions run, PR,
    deployment.
  - **Observation, not explained:** 96 trace rows in the dev ClickHouse
    carry timestamps about 2.5 h in the future. They come from 5 test runs
    whose Postgres rows no longer exist. The worker stamps UTC correctly
    (`clickhouse.py`); the origin is not determined.

## Phase backlog from the audit

- P15: A-DX-1..8, S-DX-1..3, A-TL-6, A-TR-2/3/5.
- P17: A-TL-4, A-DX-4 (in-node cancellation), S-DX-2/3, Ollama server-side cancel.
- P18: A-EV-1, -3, -5, -6, -7.
- P19: A-EV-3 (judge), -4.
- P20: A-SEC-3, -4, -6, -9, -10.
- P21/26: S-SEC-1 (CI cache), S-SEC-2 (migration guide).
- P22: A-TR-4.
- P25: A-TL-7 (lookup race in connector contracts).

## Next task

Program II is complete. Remaining steps need the owner's authorization:
- push the branch and run CI on GitHub;
- open the PR ([text](../release/PR_DESCRIPTION.md));
- deploy.

**Open items:**

- A-SC-3: queue class isolation;
- A-FE-5: header status;
- A-SC-2: the admission lock ceiling (needs a design change);
- the long-run stability of the A-SC-4 mitigation;
- CSP at the hosting layer.

**Isolation:**

- load tests must use Stagehand-only resources: separate DB/Redis index, as
  the e2e stack does;
- never restart Colima/Docker or other projects' containers.
