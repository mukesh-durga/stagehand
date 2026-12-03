# Implementation Audit (Phase 14)

Independent audit of the 13-phase runtime upgrade (`runtime-hardening` @
7c02f14), carried out on branch `enhancement-ii` on 2026-12-01.

The previous final report was treated as a set of claims to verify. Nothing in
this document is taken from that report without checking the code.

## Method

- **Four reviews over separate areas.** Three independent reviewers read the
  code cold: each was given file locations and questions, never the expected
  answers. The areas were:
  1. distributed execution;
  2. side effects, routing and evaluation;
  3. API security and deployment.

  I reviewed the fourth area myself: traces, usage, WebSocket and live delivery.
- **Evidence levels.** Each finding below carries one of these:
  - **reproduced**: a regression test fails on the old code and passes after the fix;
  - **confirmed (reading)**: the code path was traced, and in some cases a scratch probe was run;
  - **reported**: an auditor's code-reading finding that a test has not yet reproduced. These are scheduled for the phase that owns them, which must reproduce them before fixing.
- **Test baseline before this audit:** API 226, worker 233 and web 7, all passing.
- **How the existing tests exercise infrastructure:**
  - Worker durability tests (`test_durable`, `test_idempotency`, `test_parallel_durable`) use **real Postgres and real Redis Streams**.
  - API tests use real Postgres, but an **in-memory FakeRedis** for dispatch, rate limits and admission. XADD/consumer interplay is therefore covered only on the worker side.
  - WebSocket tests use a fake async Redis.
  - `InjectedCrash` unwinds only the scheduler thread. Sibling node threads keep running inside the test process, so the parallel crash tests do not model a real process death. The process-level SIGKILL benchmarks do.

## Summary

| Area | Verified claims | Defects found | Fixed in Phase 14 | Scheduled |
|---|---|---|---|---|
| Distributed execution | 11 | 8 + 3 suspected | 0 | Phase 15 / 17 |
| Side effects & routing | 9 | 7 + 1 latent | 3 | Phase 15 / 17 |
| Evaluation validity | 8 numbers reproduced exactly | 7 | 2 (doc corrections) | Phase 18 / 19 |
| API security & deployment | 9 | 10 + 3 suspected | 4 | Phase 20 / 21 / 26 |
| Traces, usage & WebSocket | 4 | 6 | 3 | Phase 15 / 22 |

**No stale worker can commit after a takeover, and no path overwrites a
terminal run.** Those two core claims hold. The most serious defects found
were:

- an authentication rate limit that any random `Authorization` header bypassed (High, fixed);
- open WebSockets pinning database connections, so about 30 viewers starve the API (Medium-High, fixed);
- a mid-run database error that crashes the worker process instead of failing the run (Medium-High, Phase 15);
- a budget under-count after a crash with parallel branches (Medium, Phase 15).

## Verified claims

| Claim | Evidence | Infra |
|---|---|---|
| Lease acquire is one conditional UPDATE that increments the fencing token and attempt count | `run_store.py` acquire; `test_concurrent_acquire_admits_exactly_one` | real PG |
| A stale worker cannot commit after a takeover (`SELECT … FOR UPDATE` on owner and token) | `_fence`; `test_stale_worker_cannot_write_after_takeover`, `test_stale_worker_cannot_perform_transactional_effect` | real PG |
| Terminal state is written at most once; dead-letter, cancel and resume writes are conditional | `finish()` fences on `status='running'`; `_DEAD_LETTER_SQL` | real PG |
| XACK happens only after the terminal commit; redelivery of a finished run is acked as a duplicate | `consumer._execute`; `test_crash_after_completion_before_ack_is_deduplicated` | real PG + Redis |
| Recovery uses the pinned version and reuses completed checkpoints | `execute_run_under_lease`; `test_durable` recovery tests | real PG + Redis |
| A transactional side effect is exactly-once within Postgres | `receipts._transactional`; `test_concurrent_invocations_execute_once`, `test_crash_inside_transaction_leaves_no_effect` | real PG |
| A non-idempotent external side effect is never blindly retried | `receipts._external`; `test_crash_mid_call_is_not_blindly_retried` | real PG + Redis |
| The idempotency key is stable across attempts (`call_index` is always 0) | `receipts.idempotency_key` | code |
| The API and worker condition DSLs are equivalent | identical apart from docstrings; shared `infra/condition_vectors.json` | unit |
| Router skip propagation is correct for router→router, diamonds and mixed fan-in | auditor scratch tests plus `test_router` | real PG |
| Every routing table number in `experiments.md` reproduces exactly from the committed outcome files | rerun of `run_policy`/`oracle` over `evals/results/*` | offline |
| Admission control is atomic: advisory lock before the counts | `run_service._admit`; `test_admission_is_atomic_under_concurrency` | real PG |
| WebSocket authorization happens before accept, and the token is never echoed | `ws.py`; `test_websocket_rejects_other_users_run` | real PG |
| Every object-id REST route resolves ownership, returning 404 for foreign ids (enumerated route by route) | `authz.require_*`; `test_other_users_resources_are_not_found` (16 probes) | real PG |
| Docker images run as non-root; `.env` is excluded from images | Dockerfiles, `.dockerignore` | files |

## Defects

Severity runs Critical, High, Medium, Low. **Status** is either the Phase 14
fix (with the test that reproduces the defect) or the phase that owns it.

### Distributed execution (DX)

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-DX-1 | Med-High | **A mid-run DB error crashes the worker.** `RunStore` writes outside `run_fenced` never roll back. The `_fail` → `finish()` path then raises `InvalidRequestError`/`InternalError`, which neither `_fail`, `_handle` (catches only `OperationalError`) nor `Worker.run` catches. Consequences: the process exits, a lost commit response is never acked cleanly, and if `finish` had committed, usage rows are never written. A JSONB-rejected output (`\u0000`) would re-execute the node and kill a worker on every redelivery. | reported; auditor probe confirmed the session states | **Fixed (P15)**: `test_db_statement_error_mid_run_fails_the_run_cleanly`, `test_lost_commit_response_mid_run_leaves_run_recoverable` (both failed before) |
| A-DX-2 | Medium | **The persisted budget can under-state in-flight spend.** The checkpoint write's budget snapshot is taken outside `store.lock`, so it can overwrite a newer reservation written by a parallel branch. A crash then loses that reservation, which contradicts the "never under-states" comment. | reported | **Fixed (P15)**: `test_checkpoint_never_overwrites_a_newer_reservation` (failed before) |
| A-DX-3 | Medium | **Duplicate messages can dead-letter a recoverable run.** `max_deliveries` is per message, not per run. A stale duplicate reclaimed while another worker holds the lease accumulates deliveries until `_DEAD_LETTER_SQL` runs. That marks the run `dead_lettered` if the lease has just expired, and records a misleading DLQ entry otherwise. | reported | **Fixed (P15)**: attempt-based poison detection; 3 tests (failed before) |
| A-DX-4 | Medium | **Cancellation and lease loss are not seen during a node.** The scheduler checks only between waits. A long node keeps retrying and calling the provider (reserving budget each time), and is checkpointed COMPLETED before the run is cancelled. | reported | **Fixed (P15)** between calls: `test_cancel_during_a_retrying_node_stops_further_provider_calls`; **fixed (P17)** during a call: the model call is aborted (`test_user_cancel_interrupts_a_long_model_call`) |
| A-DX-5 | Low | **A heartbeat can undo a graceful handoff.** The renewal SQL does not check expiry, and `release_for_handoff` runs before `heartbeat.stop()`. Liveness only. | reported | **Fixed (P15)**: `test_heartbeat_cannot_revive_a_released_lease` and the `OwnershipMachine` property (mutation-checked) |
| A-DX-6 | Low | **Trace emission is not fenced.** After a takeover, a stale worker can still emit `model_completed`/`node_failed` for a run the new owner is executing. | confirmed (reading) | **Mitigated (P15)**: suppressed once the loss is known, and events tagged with `fencing_token`; window documented |
| A-DX-7 | Low | **Resume does not clear `cancel_requested_at`**, so a resumed run cancels immediately. | reported | **Fixed (P15)**: `test_resume_clears_an_old_cancel_request` |
| A-DX-8 | Low | **Test fidelity: `InjectedCrash` does not stop sibling node threads.** The parallel crash test does not assert the sibling's call count. | confirmed (reading) | **Fixed (P15)**: `cancel_event` is set when the scheduler exits with work in flight |
| S-DX-1..3 | Low (suspected) | 1. The final `session_scope` commit/close does not take `store.lock`.<br>2. There is no `lock_timeout`: the sweeper holds row locks during Redis XADDs, and a transactional tool that timed out keeps the row lock, so a waiting acquire can take over a healthy run.<br>3. `fail()` races `cancel_event` and can start an unrecorded provider call after the run is terminal. | reported | **P15**: S1 fixed (`RunStore.close`), S2 mitigated (`lock_timeout` 10 s), S3 narrowed (`cancel_event` set before terminal bookkeeping); **P17**: abandoned model calls are now aborted; transactional effects no longer hold the row lock past their timeout (S2); a model call still in flight when the run turns terminal is aborted (S3) |

### Side effects and routing (TL)

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-TL-1 | Medium | **An effect that happened was recorded as "no effect".** An external call that returned output failing its schema was settled `failed`, meaning "definitely no effect", so recovery could send it again. | **reproduced**: `test_effect_with_invalid_response_is_never_resent` | **Fixed**: the receipt records `succeeded` before validation; reuse re-validates |
| A-TL-2 | Medium | **Replay repeats side effects.** A new `run_id` means new idempotency keys. This was undocumented. | confirmed (reading) | **Documented** (`tool-idempotency.md`); replay is a re-execution by design |
| A-TL-3 | Medium | **A handle-less edge from a branched router passed validation, but its target was always skipped**, and the run still reported `completed`. | **reproduced**: `test_invalid_routers_are_rejected[without a branch]`, `test_branched_router_edge_without_handle_is_rejected` | **Fixed**: rejected at save time (API) and at run time (worker). One existing test fixture that relied on an edge from an undeclared branch, which the API already rejected, was corrected. |
| A-TL-4 | Medium | **A side-effect timeout abandons a thread that is still running.** For transactional tools it keeps `store.lock` and the row lock, so the node fails on timeout while the abandoned transaction later commits the ticket. | reported | **Fixed (P17)**: inline + Postgres `statement_timeout`; reproduced first (ticket committed for a failed node), `test_transactional_side_effect_timeout_cannot_commit_later` |
| A-TL-5 | Low | **A receipt could be resolved while the run was not paused**, that is, while an attempt might still be in flight. | **reproduced**: `test_resolve_requires_paused_run` | **Fixed**: returns 409 unless the run is `needs_reconciliation` |
| A-TL-6 | Low | **A reused `succeeded` receipt ignores a changed input fingerprint.** The old result is returned silently. | reported | **Fixed (P15)**: flagged `input_changed` in the trace (`test_reused_receipt_flags_changed_input`) |
| A-TL-7 | Latent → High with a lookup tool | **A `lookup`-class reconcile races an in-flight attempt.** A lookup made while an earlier attempt can still reach the target misses it, and the operation runs twice. Phase 25 added the first lookup tool (`docstore@1`) and reproduced it: an abandoned 300 ms attempt that lands at 1.5 s → 2 documents. | **reproduced**: `test_without_the_deadline_wait_the_lookup_race_duplicates` | **Fixed (P25)**: every attempt records a deadline, sent as `X-Request-Deadline` and enforced by the target; the guard looks up only after the latest deadline + clock skew (`test_lookup_waits_for_an_in_flight_attempt_a_tl_7`: 1 document). Requires targets that enforce deadlines ([integrations.md](../integrations.md)) |
| A-TL-8 | Low | **Condition quirks.** `eq` coerces numeric strings and `in` does not; the depth check allows six levels. | reported | Documented |

### Evaluation validity (EV)

| ID | Sev | Finding | Status |
|---|---|---|---|
| A-EV-1 | Medium | **The headline "96.3% quality at −20.5% latency" measures a frozen greedy policy (`exploit()`), not production `select_model`**, which keeps exploring. The auditor's production-style replay gave about 94% quality at about −31% latency. | **Docs corrected**; **P18**: replay reports the live production policy (92.6% of strong quality at −30% latency with c = 1), and an online experiment runs it ([routing.md](../routing.md)) |
| A-EV-2 | Low | **Wrong split sizes.** The split is 82/120, not 80/122. | **Fixed** in README and `experiments.md` |
| A-EV-3 | Medium | **"±" values are spreads across task orderings, not confidence intervals.** Each task was run once per model. Judge Pearson 0.14 at n=24 cannot be told apart from 0. | **Fixed (P18/P19)**: bootstrap 95% intervals in routing (P18) and the suite (P19). The 0.14 was shown to be range restriction: judges correlate 0.59–0.62 with the reference on constructed outputs with a known order ([eval-suite.md](../eval-suite.md)). Repeated sampling showed 0 judge disagreement (0 of 192). |
| A-EV-4 | Low | **Held-out tasks are not out-of-distribution.** They come from the same templates, and the rule table cannot be shown to predate the results. | **Mitigated (P19)**: tuning/dev/heldout/adversarial splits, with a `tasks_for` guard that raises on learning or selecting from held-out. Held-out is still the same distribution (documented); not fixable with synthetic data. |
| A-EV-5 | Medium | **The offline reward is not the production reward.** Offline uses per-call latency and tokens. Production uses whole-run latency, cost divided by budget when cost > 0, and the API lacks the summary, tool and json scorers. | **Fixed (P18)**: per-step reward with fixed references, one formula in worker and API pinned by `infra/reward_vectors.json`. **Gap closed (P19)**: the API gained `keyword_coverage` (same formula as the offline summary scorer), `tool_sequence` and `grounding`; JSON was already `json_schema`. |
| A-EV-6 | Medium | **Reward goes to the wrong model or node.** The whole run's reward is credited to every routing decision's *selected* model, even when the fallback produced the answer, and it is not split per node. | **Fixed (P18)**: reward only to the routed model and only if it answered (`test_fallback_answer_is_not_credited_to_the_routed_model`); per-step latency/tokens |
| A-EV-7 | Low-Med | **Concurrent evals can double-count or lose routing updates.** The upsert reads before writing without a lock, and a first-insert race raises `IntegrityError`. | **Fixed (P18)**: idempotent decision log, no read-modify-write counters (`test_concurrent_quality_updates_reward_each_decision_once`) |

### API security and deployment (SEC)

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-SEC-1 | **High** | **The rate-limit identity was the unverified `Authorization` header suffix.** A random header per request meant unlimited sign-in, signup and eval calls. | **reproduced**: `test_auth_rate_limit_ignores_unverified_authorization_header`, `test_rate_limit_identity_uses_verified_subject` | **Fixed**: auth endpoints count per IP; others per *verified* `sub`, falling back to IP |
| A-API-1 | Med-High | **An open WebSocket held its DB session idle in a transaction for the socket's lifetime.** pool_size plus overflow (30) sockets starve every REST request. | **reproduced**: `test_ws_does_not_hold_db_transaction_while_streaming` | **Fixed**: the transaction ends right after authorization |
| A-API-2 | Medium | **A WebSocket for a run without a terminal live event polled forever.** This covered runs cancelled while queued, dead-lettered runs, and runs whose live list had expired. | **reproduced**: `test_ws_ends_for_finished_run_without_live_events` | **Fixed**: periodic status check; after two terminal observations the server sends `{"type": "end"}` and closes |
| A-SEC-3 | Medium (conditional) | **The left-most `X-Forwarded-For` entry is trusted** when `TRUST_PROXY_HEADERS=true`, which appending proxies make spoofable. Without the setting, all users share the proxy IP's bucket. | reported | **Fixed (P20)**: with `TRUST_PROXY_HEADERS`, the client is the entry `TRUSTED_PROXY_HOPS` from the right (tested) |
| A-SEC-4 | Low | **Chunked over-limit bodies get 400, not 413.** They are still cut off, so there is no bypass. | auditor probe | **Fixed (P20)**: the body-limit middleware replaces the framework's 400 with 413 (tested) |
| A-SEC-5 | Low-Med | **Public `/health/*` endpoints returned driver errors** (host, port, DB user). | **reproduced**: `test_public_health_checks_do_not_leak_driver_errors` | **Fixed** |
| A-SEC-6 | Low | **`/ops/workers` and `/ops/overview` show global queue and worker data to any user.** | confirmed (reading) | **Fixed (P20)**: `/ops/queue`, `/ops/workers`, global sections of `/ops/overview` and production `/metrics` are admin-only; role from the DB per request (tested) |
| A-SEC-7 | Low | **Resume skipped admission control.** | **reproduced**: `test_resume_is_subject_to_admission` | **Fixed** |
| A-SEC-8 | Low | **Redaction masked `*_tokens` counts** (`consumed_tokens` and similar), wiping budget figures from traces. | **reproduced**: `test_token_counts_are_not_redacted` | **Fixed** |
| A-SEC-9 | Low | **24 h JWT in `localStorage` with no revocation.** This was already documented. | — | **Fixed (P20)**: 15-min access token in memory, bound to a revocable session; rotating HttpOnly refresh cookie with reuse detection; CSRF token + Origin check (tested, incl. an 8-way race) |
| A-SEC-10 | Low | **Weak development defaults.** The example `JWT_SECRET_KEY` is weak; Redis, ClickHouse and Postgres are published on all interfaces without passwords, so a LAN peer could inject fake live events. | confirmed (files) | **Partly fixed (P20)**: dev ports bound to 127.0.0.1; example secret blank with generation instructions. Data-store passwords for hosted use: Phase 26 |
| A-SEC-11 | Low | **The tool-receipts API returned raw worker ids** (`host:pid:suffix`) to owners. The trace and checkpoint APIs already reduced them. | found in Phase 22 e2e; `test_receipt_worker_ids_hide_host_and_pid_from_owners` | **Fixed (P22)** |
| S-SEC-1 | suspected | **CI may fail at setup.** `setup-python` with `cache: pip` and no `cache-dependency-path` finds no `requirements.txt`; `push` also does not trigger for `enhancement-ii`. | reported | **Fixed (P26)**: explicit `cache-dependency-path` per job; `enhancement-ii` added to `push`. YAML validated locally; **not yet run on GitHub** |
| S-SEC-2 | suspected | **Migration operational risks:**<br>- 0012/0016 create indexes without `CONCURRENTLY`;<br>- downgrading 0013 drops unresolved receipts;<br>- downgrading 0015 drops ownership;<br>- runs that were `running` at upgrade time (`attempt_count=0`) are never recovered;<br>- the round-trip test checks schema only. | reported | **Documented (P26)**: [release/MIGRATION.md](../release/MIGRATION.md) covers each risk. Data-carrying upgrades were rehearsed from `main` and Program I (`scripts/upgrade_check.py`) |

### Traces, usage and live delivery (TR)

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-TR-1 | Low | **Cancellation was emitted as `run_failed("cancelled: …")`.** The UI parsed the message text to tell them apart. | **reproduced**: `test_user_cancellation_stops_the_run` (now also asserts the terminal event) | **Fixed**: new terminal event `run_cancelled`; the UI handles both |
| A-TR-2 | Low | **Per-model usage rows are missing for recovered runs.** Usage is built from the final attempt's in-memory events, so model calls from earlier attempts are absent; run totals stay correct. | confirmed (reading) | **Fixed (P15)**: `test_recovered_run_records_usage_for_every_attempt` (failed before) |
| A-TR-3 | Low | **Usage is recorded in a separate transaction after the terminal commit.** A crash in between loses usage for good, because redelivery acks the run as a duplicate. | confirmed (reading) | **Fixed (P15)**: usage written in the terminal transaction (`test_usage_commits_with_the_terminal_state`) |
| A-TR-4 | Low | **The WebSocket closes on `run_needs_reconciliation`.** After a resume, a viewer must reconnect to see the rest. | **reproduced**: `test_ws_streams_past_an_old_pause_of_a_resumed_run` failed before | **Fixed (P22)**: pause is not terminal; `paused` message + client `resume()`; e2e pause → resolve → resume continued at the next offset with 0 duplicates |
| A-TR-6 | Low | **Live catch-up trusted a bare count.** The client sent `?after=<events received>`. Two cases broke it:<br>- the server skipped unreadable items, so the count drifted;<br>- the list was recreated after expiry or a Redis restart, so the server waited at a stale offset and missed new events.<br>There was no de-duplication. | confirmed (reading); `test_ws_reports_a_recreated_list_and_restarts_from_zero` | **Fixed (P22)**: `stream_offset` per event, `last_event_id` check, `stream_reset`, client de-duplication by `event_id`, post-stream backfill from the trace store |
| A-TR-7 | Low | **The run page did not stream.** A running run showed a snapshot until Refresh. The builder re-rendered on every event (one React render per WebSocket message), and "show all" rendered every row (1.3 s of markup at 100k events). | measured (`scripts/trace-scale.tsx`) | **Fixed (P22)**: run page streams; one render per frame; paged timeline |
| A-TR-5 | Low | **Dead-lettered runs emit no terminal trace event**, so the live list gets no TTL. | confirmed (reading) | **Fixed (P15)**: the poison dead-letter emits a terminal event |

### Browser-level findings (FE), Phase 23

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-TL-9 | Medium | **Reconciliation through the UI could not succeed.** "It happened" stored `{"resolved_by_operator": true}`; on resume the worker validated it against the tool's output schema, and the run ended `failed` after the operator confirmed the effect. | `e2e/reconciliation.spec.ts` (failed before); `test_succeeded_resolution_needs_a_result_the_tool_could_return` | **Fixed (P23)**: the API validates the observed result (422 names the fields); the UI collects it, pre-filled from the output schema |
| A-FE-1 | Low | **"Max cost (USD)" on agent nodes did nothing.** The engine never read it, and the UI had no way to set the real per-run budget. | `grep maxCostUsd apps/worker` (no reader) | **Fixed (P23)**: field removed; the builder has a run cost limit (`run_config.max_cost_usd`); `e2e/budget-cancel.spec.ts` |
| A-FE-2 | Low | **"Run eval" always requested `llm_as_judge`.** It failed (409) wherever `JUDGE_MODEL` is unset, which is the default, and showed only "Failed to run eval." | `e2e/analysis.spec.ts` | **Fixed (P23)**: evaluators selectable (judge opt-in); the server's reason is shown |
| A-FE-3 | Low | **Sign-out landed on `/signin`, not the public site.** Clearing the session let the route guard redirect first. | `e2e/auth.spec.ts` | **Fixed (P23)** |
| A-FE-4 | Low | **Builder config labels were not associated with their inputs** (accessibility). | `getByLabel` found nothing | **Fixed (P23)**: labels wrap their controls |
| A-FE-5 | Info | **Header API/DB status reads "Unknown" until the Dashboard is visited.** The "Saved" indicator also disappears after a new workflow's first save. | screenshots | **Fixed (P28/P29)**: health is polled by the app shell (`useHealthPolling`, shared store, single in-flight request); `appStore.test.ts`. The builder now shows Saved, Modified or Error at all times. |

### Sustained load and scalability (SC), Phase 24

Found by `benchmarks/soak.py` ([scalability.md](../scalability.md)).

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-SC-1 | Medium | **Redis memory grew with every run for 24 h.** Each run's live event list (~14 KB) kept a 24 h TTL after the run ended. Stagehand's Redis has no `maxmemory`, and its VM has 3 GiB shared with other projects: at a sustained 17 runs/s the steady state would be ~20 GB. | sustained run: Redis 33 → 176 MB in 10 min, one key per run, TTL ≈ 86,400 s | **Fixed (P24)**: `LIVE_EVENTS_TTL_SECONDS`, default 15 min (late joins get `end`/`stream_reset` and read the trace store, Phase 22). Verified with a 60 s TTL: keys plateau at rate × TTL; `test_live_list_ttl_is_short_and_configurable` |
| A-SC-2 | Medium | **Run creation is serialized by one global advisory lock.** Admission (`pg_advisory_xact_lock`) holds the lock across the counts, the insert and the commit. In a CPU-saturated API process every round trip inside the lock also waits for the GIL, so the hold time grows with load and throughput degrades past the knee instead of flattening. | 4,533 of ~4,550 waiting-session samples were on that lock; 2 API processes: 146 runs/s at 260 offered after 180 at 200 | **Mitigated (P24)**: the three scope counts are one statement (6 → 4 round trips under the lock); +10–16% at 240/s offered (2 A/B pairs). The lock remains the ceiling for run creation; see scalability.md for options |
| A-SC-3 | Low | **No class isolation in the run queue.** One FIFO stream: past the mixed-workload knee, 70 ms runs wait behind 6 s runs (short p99 36 s at 50/s offered). Admission limits (`MAX_INFLIGHT_RUNS`) bound the wait but do not prioritise. | `saturation_mixed.json` | **Fixed (P28)**: two lanes, short-first with aging and a long-slot cap. Short-run p99 queue wait 25–26 s → 3–4 s, throughput +17–21%; long runs' p99 +7–34% ([scalability.md](../scalability.md#queue-lanes-a-sc-3)). A first weighted round-robin design was measured as harmful and replaced. |
| A-SC-4 | Info | **`stagehand-clickhouse` restarted again** (RestartCount 24) during the 200 runs/s sweep. Its error log shows the same `system.metric_log` merges hitting its 2.55 GiB limit as in Phase 22. ClickHouse took no Stagehand traffic in these experiments; whether the VM-resident Redis load contributed cannot be ruled out. | `docker inspect`, `clickhouse-server.err.log` | **Mitigated (P26)**: `infra/clickhouse/config.d/system-logs.xml` disables `metric_log`, `trace_log`, `text_log`, `asynchronous_metric_log` and `error_log`, the five tables named in the out-of-memory errors (Stagehand reads none of them). After recreating the container, no new rows were written to them. Absence of restarts over a long period is **not yet demonstrated**. |

### Release-candidate review (RC), Phase 26

Found by `scripts/clean_install_check.sh` and `scripts/upgrade_check.py`.

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-RC-1 | Low-Med | **A heartbeat right after `finish()` dropped the run's terminal trace event.** `finish()` commits the terminal state before `emit_run_completed()`, and the heartbeat is stopped only after the run returns. A tick in that window was refused, so it set `lease.lost`, and the emitter suppressed `run_completed` (and logged a false "lease lost"). The run row was correct; the live stream and trace lacked the terminal event. | clean-install log: `lease renewal refused; lease lost` 0 ms before `completed (attempt 1)` | **Fixed (P26)**: a refused renewal checks whether the run ended under this lease's fencing token (`finished_under_lease`), and dead-lettered runs still count as lost. Tests: `test_heartbeat_after_finish_does_not_mark_the_lease_lost` (with takeover and dead-letter negative controls) and `test_run_completed_is_emitted_when_a_heartbeat_ticks_right_after_finish`; both fail without the fix |
| A-RC-2 | Medium | **A fresh install from `.env.example` did not start.** Blank `CLICKHOUSE_ENABLED=` / `WORKER_ENABLED=` / `HOSTED_DEMO_EXECUTION=` failed boolean parsing in both services. | clean install #1 | **Fixed (P26)**: blank means unset/default. Tests: `test_blank_template_values_mean_unset` (api) and `test_blank_template_values_fall_back_to_defaults` (worker) |
| A-RC-3 | Medium | **Unpinned lint tool.** A fresh dev install pulled the newest `ruff`, which reports 171 errors on unchanged code, so the first GitHub CI run would fail. | clean install #2 | **Fixed (P26)**: `ruff==0.15.18` pinned in both `pyproject.toml` files |
| A-RC-4 | Info | **Runs queued on `main`'s legacy Redis list wait `REDISPATCH_AFTER_SECONDS` (300 s) after an upgrade.** Migration 0012 marks them dispatched, so only the sweeper's re-dispatch picks them up. This is by design, but was undocumented. | `upgrade_check.py --from main` | **Fixed (P28)**: the outbox sweeper bridges `queue:workflow_runs` onto the stream on its next pass (`dispatcher.drain_legacy_list`); `tests/test_durable.py::test_runs_on_the_legacy_list_are_bridged_without_waiting` |

### Final security remediation (P27), Phase 27

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-P27-1 | High | **A burst of concurrent requests deadlocked the API.** Sync dependencies and routes run on AnyIO's 40 threads but share the DB pool (30 connections). Under a burst, every thread blocked waiting for a connection, while the requests holding connections needed a thread to finish and release them. The API answered nothing for 30 s (pool timeout), then failed every waiting request with a 500. | E2E: 480 concurrent requests → 480 `QueuePool limit … timed out` in the API log, 80 × 500, test timeout | **Fixed (P27)**: `ConcurrencyLimitMiddleware` admits at most pool-size requests; the rest wait in the event loop and get 503 + Retry-After after 10 s. `tests/test_concurrency_limit.py` (fails without the fix); the E2E finishes 480 requests in about 2.6 s |
| S-P27-1 | Medium | **No Content-Security-Policy** (open since Phase 26). | — | **Fixed (P27)**: API deny-all CSP and headers; web strict CSP (meta + preview headers + `vercel.json`); `e2e/security.spec.ts` checks for zero violations on the production build |
| S-P27-2 | Medium | **DNS rebinding and private-network egress for connectors.** The allowlist was by hostname only; an allowed name could resolve to loopback, RFC 1918 or the metadata service. | — | **Fixed (P27)**: `netpolicy.py` resolves once, validates every address and connects to the validated one; redirects are refused. `tests/test_egress_policy.py` |
| S-P27-3 | Low | **Plugin registration was unbounded.** A plugin could register again after start-up, or overwrite another plugin's provider. | — | **Fixed (P27)**: sealed API, no shadowing, module-name check, audit log. Plugins remain unsandboxed, trusted code (documented) |
| S-P27-4 | Low | **No upper bound on access-token lifetime.** The local `.env` used 1440 minutes. | `.env` | **Fixed (P27)**: production at most 60 minutes, `SESSION_DAYS` 1–90; local override corrected |
| T-P27-1 | Info | **Concurrent API suites on one database interfere.** `test_admission_is_atomic_under_concurrency` commits real rows, and a concurrently running suite's global-capacity test counts them (1 of 9 concurrent full-suite runs). `test_other_users_resources_are_not_found` (Phase 24) was **not reproduced** in 82 runs. | 9 concurrent full runs, 73 targeted runs | Documented: run one suite per database (CI does) |

### Runtime correctness (P28), Phase 28

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-P28-1 | Medium | **Trace timestamps were stored 5 hours in the future on this host.** `clickhouse_connect` interprets a naive `datetime` as local time. The worker and the API wrote naive UTC, so on a host whose zone is behind UTC (here America/New_York) every ClickHouse event was shifted forward. | `test_trace_timestamps.py` with `TZ=America/New_York`: offset +18,000 s before the fix | **Fixed (P28)**: aware UTC on write (worker `utc_aware`, API `_utc_aware`), and naive values read back are marked UTC (`trace_service._as_utc`). Rows already stored are not rewritten. |
| A-P28-2 | Medium | **Downgrade migrations drop tables and columns that hold data, without warning.** | `alembic downgrade` on a seeded database | **Fixed (P28)**: `app/db/migration_guard.py`. Every data-dropping downgrade refuses to run while the data exists, unless `STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE=1`. The data each downgrade deletes is listed in [release/MIGRATION.md](../release/MIGRATION.md). Tests: `test_downgrade_refuses_to_delete_data_without_explicit_consent`, `test_every_dropping_downgrade_is_guarded`. |
| A-P28-3 | Low | **Long runs blocked short runs in the single FIFO queue** (A-SC-3). | `saturation_mixed` | **Fixed (P28)**; see A-SC-3. |
| A-P28-4 | Info | **ClickHouse restart loop caused during this phase.** The first low-memory config set `background_pool_size=4`. ClickHouse's start-up check rejects that (`number_of_free_entries_in_pool_to_execute_mutation` 20 > 8). `stagehand-clickhouse` restarted 10 times over about 2 minutes. | `docker logs stagehand-clickhouse` | **Resolved (P28)**: the setting was removed and the file was start-tested in a throwaway container before it was mounted. No data was lost (9,327 trace rows before and after). Only the Stagehand container was affected. |
| A-P28-5 | Info | **ClickHouse memory** (A-SC-4 follow-up). | `system.parts`, RSS | **Mitigated (P28)**: `infra/clickhouse/config.d/low-memory.xml` sets a 1 GiB server cap, smaller caches, vertical merges and log rotation. A stuck `metric_log` merge finished (6 parts → 1); RSS fell from 505 to 252 MiB. Long-run stability is still **not demonstrated**. |
| A-P28-6 | Info | **Worker failure under host load** (Phase 21 attribution re-checked). | 4 worker suites with 6 CPU burners | **Not reproduced**: 447 passed each time; consistent with the earlier attribution to concurrently running suites. |

### Product experience (P29–P37), Phases 29–37

| ID | Sev | Finding | Evidence | Status |
|---|---|---|---|---|
| A-P33-1 | Medium | **A finished run could show an empty trace.** The worker writes trace rows in batches (up to `TRACE_FLUSH_INTERVAL_MS`, 500 ms, after the event), so a run is marked completed before its last rows are stored. A run page opened in that window read an empty or partial history and never read it again. | E2E `analysis.spec.ts`: `GET /runs/{id}/trace` returned `[]` for a completed run; the debugger showed "0 nodes finished" | **Fixed (P33)**: while the run is final and the stored trace has no run-ending event, `useRunTrace` reads it again with backoff (300 ms doubling, 5 tries). |
| A-P36-1 | Low | **Navigating away while a session restore is in flight can sign the user out.** The browser aborts the refresh response that carries the rotated cookie, but the server has already rotated the token. The next page presents the old cookie, and every retry within the 10 s reuse-grace window gets 409, so the client gives up and shows sign-in. After the grace window the same cookie would count as reuse and revoke the session. | E2E `auth.spec.ts` (the test navigated within milliseconds of a reload); API log: three `409` refreshes, no `200` | **Fixed (P38) without weakening the server.** The refresh request is sent with `keepalive`, so the browser completes it and stores the rotated cookie even when the page unloads; tabs refresh one at a time under a Web Lock; a refresh that finishes after sign-out cannot restore the session; another tab signing out signs this one out. Reuse detection and revocation are unchanged. `e2e/auth-refresh.spec.ts` holds a lock on the session row so the refresh is provably in flight inside the server while the page navigates away; with `keepalive` removed the test fails (lands on `/signin`), with it the session survives past the 10 s reuse window. |
| A-P36-2 | Low | **Accessibility violations found by axe.** <ul><li>`text-primary` on dark surfaces: 3.5:1.</li><li>A validation list with `role="alert"` on the `<ul>`: list items without a list.</li><li>`aria-controls` pointing at missing tab panels.</li><li>A scrollable `<pre>` that keyboard users could not reach.</li><li>A logo at reduced opacity below 4.5:1.</li></ul> | `e2e/redesign.spec.ts` (WCAG 2.1 A/AA; serious and critical fail the test) | **Fixed (P36)**: <ul><li>`text-accent-foreground` instead;</li><li>the alert wraps the list;</li><li>tabs reference panels only when the page renders them (`idBase`);</li><li>`tabIndex=0` on the `<pre>`;</li><li>the opacity was removed.</li></ul> |
| A-P36-3 | Low | **Pages scrolled sideways on phones.** <ul><li>`sr-only` on a `<table>` does not shrink it, because tables ignore `width: 1px`, so the charts' hidden data tables were up to 527 px wide.</li><li>Grid cells grew to fit wide tables.</li></ul> | `redesign.spec.ts`, 390 px viewport | **Fixed (P36)**: <ul><li>the hidden table sits inside an `sr-only` wrapper;</li><li>grid tracks use `minmax(0, …)`.</li></ul> Dashboard, workflows, runs, routing and demos fit 390 px. |
| A-P32-1 | Low | **React Flow's built-in styles for the `input`/`output` node types drew a 150 px box behind those nodes.** Code splitting made React Flow's stylesheet load after ours. | screenshots; `builder.spec.ts` | **Fixed (P32)**: overrides scoped under `.react-flow`. The builder test's fit-view helper now waits for nodes to be measured, which React Flow requires before it can fit them. |
| A-P37-1 | Medium | **The demos page mislabelled a recording.** Every recording was headed "qwen2.5:0.5b / qwen2.5:3b on Ollama", including the crash-recovery one, which ran on the mock provider with 1.5 s per call. | release screenshot `10-demos.jpg`; `run_reference_workflows.py` (C uses `MODEL_PROVIDER=mock`) | **Fixed (P37)**: each recording names its own source. |
| A-P37-2 | Low | **The crash-recovery reproduction command on `/demos` failed.** `run_reference_workflows.py --only C` exited with an argparse error, because `--cheap` and `--strong` were required even for the mock-provider workflow. A C-only run would also have overwritten the recorded Ollama model names. | ran the command | **Fixed (P37)**: model names are required only for A and B, and a C-only run leaves the recorded models alone. Re-run on 2026-12-02: completed on attempt 2, 1 ticket, only the in-flight step (`metrics`) ran twice, matching the recording. The recorded file was restored afterwards, so the page still shows the 2026-12-01 recording. |
| A-P37-3 | Info | **Builder layout.** <ul><li>Opening the live run panel shrank the canvas without refitting, so the graph slid under the minimap.</li><li>The router condition's three columns cut "contains" to "conta".</li></ul> | release screenshot `05-builder-live-run.jpg` | **Fixed (P37)**: <ul><li>the view refits when the panel opens or closes, and the minimap is smaller;</li><li>field and operator share a row and the value gets its own, with accessible labels.</li></ul> |

### Final debugging pass (P38), 2026-12-02

Found by running the whole system on real local inference (Ollama), walking the new-developer journey in a browser, and inspecting every page at three sizes. Every fix has a regression test.

| ID | Severity | Finding | Evidence | Status |
|---|---|---|---|---|
| A-P38-1 | High | **Renamed router branches could not be wired on the canvas.** React Flow measures handle positions per handle id; renaming `branch1` to `math` left the node's size unchanged, so the renamed handle had no measured bounds and a drag from it never started a connection. Routers could only be built through the API. | `e2e/journey.spec.ts` (3 of 5 edges connected) | **Fixed**: the node calls `useUpdateNodeInternals` whenever its branch ids change. The journey test wires two renamed branches. |
| A-P38-2 | Medium | **An agent could not be pointed at a specific installed model.** The builder offered only `cheap`/`strong`/`adaptive`, which are set by environment variables, so `llama3.2:3b` could not be used without restarting the worker. | journey step "select a real local model" | **Fixed**: optional `model` on agent nodes (validated name, overrides the policy). The builder lists the installed chat models from `GET /models`; the canvas shows the pinned model. Tests: `test_final_debugging.py`, `test_nodes.py`, `real-model.spec.ts`. |
| A-P38-3 | Medium | **The builder was unusable on phones.** Palette, canvas and config panel stayed side by side in 390 px; the canvas collapsed to zero height (`flex-1` in a column has no definite height for React Flow's `100%`) and the config panel was cut off. | `scripts/inspect-ui.mjs` screenshots | **Fixed**: below `lg` the palette becomes a strip, the canvas gets a fixed height, the config panel appears below it only when a node is selected, and the minimap is hidden. |
| A-P38-4 | Medium | **A reload while the API was unreachable signed the user out of the UI.** `auth.ts` kept the session on a network error, but the route guard treated any failed restore as "signed out" and sent the user to sign in, orphaning a live session. | `e2e/resilience.spec.ts` | **Fixed**: the guard distinguishes a rejected session (401/403) from an unreachable API (network error, 5xx, still-rotating tab), shows "Can't reach the Stagehand API", keeps the session and retries every 5 s. |
| A-P38-5 | Low | **Local inference looked like metered spending.** Costs printed as `$0.000000`; mock-provider costs were not labelled simulated. | screenshots of run, usage, diff, routing pages | **Fixed**: one formatter (`lib/format.ts`) driven by each call's `cost_source`: local calls read "free · local", mock costs "simulated". |
| A-P38-6 | Low | **Trace timestamps had a variable width.** Pydantic drops a zero fraction (`…:07Z`), so an API consumer sorting the strings put that event after `…:06.988000Z`. The web app parsed them correctly. | `validate_real_inference.py` (parallel check) | **Fixed**: always `YYYY-MM-DDTHH:MM:SS.ffffffZ`. Test: `test_final_debugging.py`. |
| A-P38-7 | Low | **Expected node failures were reported as "Unexpected error"** with a stack trace in the worker log (e.g. a configured 1 ms timeout after its retries and fallback). | dev worker log | **Fixed**: the run error names the node (`Node 'agent' failed: …`), logged as a warning; unknown errors keep the stack trace. |
| A-P38-8 | Low | **The model catalog hid installed models while Ollama was busy.** A 1 s probe timed out while Ollama loaded a model, and the failure was cached for 15 s, so the builder listed no models. | journey test | **Fixed**: 3 s probe, failures cached for 3 s, and the web client re-asks when the provider was unreachable. Test: `test_model_catalog.py`. |
| A-P38-9 | Low | **Builder and list usability.** <ul><li>The run bar had only a dollar limit, which means nothing on free local inference.</li><li>The runs list showed bare UUIDs; the run page was titled "Run".</li><li>Unknown URLs silently showed the dashboard.</li><li>The live trace panel stayed on the first six events.</li><li>Mock-only failure controls were shown when the worker runs real models.</li><li>The canvas "loop" badge read keys the engine never uses.</li></ul> | journey, screenshots | **Fixed**: token and time limits in the run bar; workflow names, reasons and badges in the runs list; run pages titled by workflow; a not-found page; the panel follows the newest event (`run-live.spec.ts`); mock controls only on the mock provider; the badge reads `executionMode`. |
| A-P38-10 | Low | **Layout defects found by inspection.** Dashboard health tiles overflowed at 1280 px; "New workflow" was cut off on phones; usage and operations headers were cramped; the router's default-branch and mode selects had no accessible names. | `scripts/inspect-ui.mjs` | **Fixed**: wrapping headers, an auto-fit health grid, `aria-label`s. |
| A-P38-11 | Low | **ClickHouse restarted uncleanly during local CI** (00:17:20 UTC, 2026-12-03). The server logged nothing from 00:16:30, the next start reported "unclean restart", Docker shows exit 0 with `OOMKilled=false`, and the `unless-stopped` policy brought it back within a second. At the time, local CI was building two container images in the same 2.8 GiB Docker VM. Nothing in this work stops or restarts the container. | `docker inspect`, `clickhouse-server.log` | **Explained (Phase 59).** Later evidence: `OOMKilled=true`, and kernel log entries show *global* OOM kills in the 2.9 GB shared VM with no swap (ClickHouse at 238 MB, plus Postgres backends). ClickHouse is the victim, not the cause. The triggering workload is not identified. Trace loss during outages is fixed (spill table). See [docs/clickhouse-stability.md](../clickhouse-stability.md). |

### Design refinement (P39), 2026-12-02

Found while redesigning the frontend and inspecting it in a browser. Only
A-P39-1 touched the backend.

| ID | Severity | Finding | Found by | Status |
|---|---|---|---|---|
| A-P39-1 | Medium | **Two ClickHouse reads at the same moment returned HTTP 500.** The API shares one `clickhouse_connect` client, which by default pins every query to one server session; ClickHouse rejects a second query in a session that is still running one. The dashboard asks for the overview and a run's trace together, so one of them failed, and the 500 had no CORS headers, so the browser reported it as a CORS error. The overview silently lost its model-latency panel. | browser console on the new dashboard | **Fixed**: the client is created with `autogenerate_session_id=False` (`apps/api/app/db/clickhouse.py`). Test: `test_clickhouse_client.py`. Checked with 48 overlapping requests: all 200. |
| A-P39-2 | Low | **Scrollable tables and code blocks could not be reached by keyboard** on the run, comparison, routing, usage and demo pages (axe `scrollable-region-focusable`), and the usage totals list had a non-`dd` child. | `apps/web/scripts/a11y-sweep.mjs` | **Fixed**: the regions take focus; the list is valid. The sweep reports 0 violations on 30 page and viewport combinations. |
| A-P39-3 | Low | **The run page's section bar floated below the header**, leaving a strip of scrolling content above it (the scroll container's padding). | recording the debugger | **Fixed**: the bar's sticky offset cancels the padding. |
| A-P39-4 | Low | **Layout at 1280 px.** The builder's empty inspector took a quarter of the canvas width, the comparison tiles wrapped, and the operations chart drew two page-wide blocks for two hours of data and listed unevaluated routes as zero rewards. | `scripts/inspect-ui.mjs`, review of each screenshot | **Fixed** in the redesign commits. |

## Scenario verdicts

These are the scenarios the program asked about specifically.

| Scenario | Can a completed step, provider call or external operation repeat? |
|---|---|
| Worker loses its lease | **Completed steps: no.** They are fenced and checkpointed. **The in-flight provider call: yes.** The new owner repeats it (at-least-once). Stale writes are rejected. |
| Worker killed during a model call | **The call repeats.** Its reservation is charged to the recovered ledger, except under the A-DX-2 race. |
| DB commit succeeds but its response is lost | **Mid-run, the worker process dies (A-DX-1).** If the checkpoint committed, the step is not repeated; otherwise it is. If the `finish` commit landed, usage is lost. |
| Tool succeeds before its receipt is committed | **Transactional: impossible**, because effect and receipt share one transaction. **External `none`-class: the run pauses for reconciliation.** Before the A-TL-1 fix, a malformed response made a re-send possible. |
| Redis delivers a duplicate | **Only one worker acquires.** The duplicate stays pending, and can wrongly dead-letter the run (A-DX-3). |
| Acknowledgement lost | **Deduplicated.** The redelivery finds a terminal run and acks it. |
| Worker resumes with stale context | **None found.** The run and checkpoints are reloaded after acquire, the version is pinned, and only the lease holder writes. |

## Untested assumptions

These assumptions are noted for later phases:

- Postgres and the workers share one clock: all lease times use `clock_timestamp()`. This is correct by construction.
- ~~Ollama does not stop server-side generation when the client disconnects.~~ Measured in Phase 17: it does stop ([cancellation.md](../cancellation.md)).
- Redis persistence (AOF/RDB) is a deployment choice. A Redis restart without persistence loses the stream, and only the outbox sweeper re-publishes.
- Pricing tables are list prices, not invoices.

## Test changes made in Phase 14

- **New tests:** 11 (API 226 → 234, worker 233 → 236), all failing on the old code and passing after the fixes.
- **Strengthened tests:**
  - `test_user_cancellation_stops_the_run` now also asserts the terminal event type.
  - The `test_router.py` `_triage(default=None)` fixture dropped an edge from an undeclared branch. The API already rejected that graph, and the new run-time check rejects it too.
- **Weakened tests:** none.
