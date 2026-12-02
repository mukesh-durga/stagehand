# Runtime guarantees

This document defines what Stagehand's execution runtime promises, where each
promise stops, and which test checks it. Phase 15 wrote it after the Phase 14
[audit](audit/IMPLEMENTATION_AUDIT.md).

Terms used throughout:

- **Owner:** the worker that holds the run's lease.
- **Epoch:** an ownership period, identified by the lease's *fencing token*.
- **Step:** one node execution.
- **Logical invocation:** one tool call, identified by `(run, node, call_index)`. That identity never includes an attempt number.

Stagehand provides **at-least-once execution with deduplication**, not
exactly-once execution. The table below says exactly what is deduplicated.

## Invariants

| # | Invariant | Enforced by | Checked by |
|---|---|---|---|
| I1 | A model call starts only if its worst-case cost and tokens fit the remaining budget | `BudgetLedger.reserve` (lock) before every provider call | `LedgerMachine` (property), `test_budget` incl. 50-thread race |
| I2 | A reservation that fits is never refused | same | `LedgerMachine` |
| I3 | Spend exceeds a limit only by a *recorded* overrun: the provider reported more than was reserved | `commit` records `overrun_*` | `LedgerMachine` |
| I4 | Consumed spend never decreases; duplicate or late settlements are no-ops | `Reservation.state` | `LedgerMachine` |
| I5 | At most one worker owns a run at a time; a run can be acquired only if it is queued, or running with an expired lease | conditional `UPDATE … RETURNING` | `OwnershipMachine` (real PG), `test_concurrent_acquire_admits_exactly_one`, `test_concurrent_recovery_admits_one_worker` |
| I6 | Fencing tokens strictly increase with every acquisition | `fencing_token + 1` | `OwnershipMachine` |
| I7 | A write succeeds only for the current epoch of a non-terminal run | `_fence`: `SELECT … FOR UPDATE` on (owner, token, `running`) in the write's own transaction | `OwnershipMachine`, `test_stale_worker_cannot_write_after_takeover`, `test_branches_completing_after_lease_loss_are_not_recorded` |
| I8 | A heartbeat never revives an expired lease and never renews someone else's | renew SQL requires `lease_expires_at > clock_timestamp()` | `OwnershipMachine`, `test_heartbeat_cannot_revive_a_released_lease` |
| I9 | A run reaches a terminal state at most once | fenced `finish` (`assert_transition`) | `OwnershipMachine` |
| I10 | Terminal runs are immutable: no lease, and no later write | `status='running'` in every fence; conditional dead-letter, cancel and resume | `OwnershipMachine` |
| I11 | A step completed and checkpointed in any epoch is never executed again in that run; recovery reuses its output | unique `(run_id, node_id)` checkpoint and reuse in the scheduler | `test_durable` recovery tests, `test_recovered_run_records_usage_for_every_attempt` |
| I12 | Recovery executes the version the run started with, even if the workflow was edited | `workflow_runs.workflow_version_id` | `test_recovery_uses_the_pinned_version_after_an_edit` |
| I13 | A message is acked only after its run's terminal (or paused) state is committed; redelivery of a finished run is acked as a duplicate | consumer order | `test_crash_after_completion_before_ack_is_deduplicated` |
| I14 | Dead-lettering is decided by how many times the *run* was started (`attempt_count > max_deliveries`), not by how often a message was delivered. A duplicate of a live run is acked, never dead-lettered | `_over_delivered`, `_dead_letter_owned` | `test_duplicate_of_live_run_is_not_dead_lettered`, `test_recoverable_run_is_recovered_not_dead_lettered`, `test_run_attempted_too_often_is_dead_lettered` |
| I15 | The persisted budget never under-states in-flight spend: every write reads the ledger under the store lock | `save_budget`, `node_finished(ledger=…)` | `test_checkpoint_never_overwrites_a_newer_reservation` |
| I16 | A database error mid-run never kills the worker:<br>- **deterministic errors** (rejected data) fail the run cleanly;<br>- **connectivity errors** (outcome unknown) leave the message pending, and recovery resumes from what committed | `RunStore._tx` (rollback on any error), `_run_owned` classification, `Worker.handle` guard | `test_db_statement_error_mid_run_fails_the_run_cleanly`, `test_lost_commit_response_mid_run_leaves_run_recoverable` |
| I17 | Usage rows commit atomically with the terminal state, and cover steps from every epoch | `finish(in_same_tx=…)` (savepoint), `build_usage_events` | `test_usage_commits_with_the_terminal_state`, `test_recovered_run_records_usage_for_every_attempt` |
| I18 | Cancellation is observed **during** a step: the heartbeat reports it, the scheduler wakes at least every 1 s, and since Phase 17 an in-flight model call is **aborted** (its connection is closed), as is a retry backoff wait. Side-effect tools are never interrupted (see [cancellation.md](cancellation.md)) | `lease.halt`, `_POLL_S`, `CallScope`, `RetryManager._abort` | `test_heartbeat_reports_cancellation_to_running_nodes`, `test_cancel_during_a_retrying_node_stops_further_provider_calls`, `test_cancellation_while_recovering`, `test_user_cancel_interrupts_a_long_model_call`, `test_cancel_interrupts_a_retry_backoff_wait` |
| I19 | Once a worker knows it lost the lease, it publishes no further trace events. Every event carries its epoch's `fencing_token` | `TraceEmitter.lease` | `test_events_from_a_worker_that_lost_its_lease_are_suppressed` |
| I20 | After a run's execution ends, threads that were abandoned at the deadline cannot touch its DB session | `RunStore.close()` | `test_closed_store_refuses_abandoned_threads` |
| I21 | Row-lock waits on worker connections are bounded (`DB_LOCK_TIMEOUT_MS`, default 10 s) | engine `lock_timeout` | `test_worker_connections_bound_lock_waits` |
| I22 | A dynamic agent executes only tools on its saved allowlist, with schema-valid arguments; repeated out-of-policy requests fail the step (`agent_policy_violation`) | allowlist + `validate_input` in `agent_loop._run_request`; the allowlist comes from the workflow version, never from model output | `test_unauthorized_tool_is_never_executed_and_repeated_requests_fail`, `test_invalid_arguments_become_an_observation` |
| I23 | An agent tool call decided before a crash is executed under the same `call_index` and arguments on recovery; calls whose observation was saved are not re-run | decision checkpointed before execution (`save_node_progress`) | `test_recovery_resumes_agent_loop_without_repeating_tool_calls` |
| I24 | A transactional side effect that times out has no effect: it is bounded by `statement_timeout` inside its own transaction, which rolls back. It cannot commit after its node failed | `SET LOCAL statement_timeout` + SQLSTATE 57014 → `ToolTransientError` in `receipts._transactional` | `test_transactional_side_effect_timeout_cannot_commit_later` |
| I25 | An aborted model call is charged its full reservation; no reservation is left outstanding | `metered_generate` (`aborted_conservative`) | `test_an_aborted_model_call_is_charged_conservatively` |
| I26 | Each adaptive routing decision is recorded once per step and rewarded at most once. Reward goes only to the routed model, only if that model answered (failure: 0; unavailable or aborted: none). A re-executed step reuses its decision | `routing_decisions` unique `(run_id, node_id)`; `WHERE reward IS NULL` / `outcome = 'pending'` guards; `record_decision` reuse | `test_concurrent_quality_updates_reward_each_decision_once`, `test_fallback_answer_is_not_credited_to_the_routed_model`, `test_recorded_decision_is_reused_on_re_execution`, API `test_failed_and_unavailable_steps_get_no_quality_credit` |
| I27 | A refresh token rotates at most once. A second presentation after the grace window revokes its whole session; within it, no tokens are issued | row locks on `refresh_tokens` and `auth_sessions`, clock read after locking (`auth_service.refresh`) | `test_parallel_refreshes_of_one_token_rotate_it_exactly_once` (8 threads, both windows; fails without the lock), `test_reusing_a_rotated_token_after_the_grace_window_revokes_the_session` |
| I28 | A revoked or expired session's access tokens are refused on the next REST request; an open WebSocket closes within `SESSION_RECHECK_SECONDS` (30 s) | session lookup in `get_user_from_token`; periodic check in the WebSocket loop | `test_logout_ends_the_session_immediately`, `test_websocket_refuses_a_revoked_session`, `test_ws_closes_an_open_stream_when_its_session_is_revoked` |

## What recovery does with each kind of work

| Kind of work in flight when the owner dies or loses the lease | On recovery |
|---|---|
| **Checkpointed step** (any node, completed) | Reused, never re-executed (I11) |
| **Repeatable computation** (agent step, read-only tool, router): started but not checkpointed | Re-executed; *at-least-once* |
| **Dynamic agent step** (tool-calling loop) | Resumes from its last saved decision or observation (I23). Saved tool calls are not re-run; a decided call that had not finished runs again with the same `call_index`, so a side effect deduplicates through its receipt. Only a model call whose decision was not yet saved is repeated. |
| **Uncertain provider (LLM) call**: request sent, response not recorded | Re-executed. The interrupted call's reservation is charged to the recovered ledger, so spend is counted conservatively (I15). Both calls may be billed by a paid provider. |
| **Idempotent side effect, transactional class** (effect and receipt in one Postgres transaction) | Exactly once *within Postgres*. Either both committed (the receipt is reused) or neither did (it executes once). |
| **Idempotent side effect, `key` class** (target deduplicates by our key) | Re-sent with the same key. Exactly once *if the target honours the key*. |
| **Non-idempotent external operation** (`none` class, outcome unknown) | **Not re-sent.** The run pauses in `needs_reconciliation` until an operator says whether it happened. A receipt can be resolved only while the run is paused. |
| **External call that returned a malformed response** | The effect is recorded as happened; the node fails; recovery never re-sends it. |

## Boundaries: what is NOT guaranteed

- **No exactly-once execution for arbitrary external systems.** Only the
  transactional class (inside Postgres) and the `key` class (if the target
  deduplicates) avoid duplicates automatically. Everything else is paused for
  a human.
- **Provider calls are at-least-once.** A call whose response was lost is made
  again. Stagehand counts both in the budget; it cannot stop a provider from
  billing both.
- **Event suppression has a window.** A stale worker can publish events
  between the takeover and the moment it notices: at most one heartbeat
  interval (default 10 s), or its next fenced write, whichever comes first.
  Each event's `metadata_json.fencing_token` identifies its epoch.
- **Cancellation interrupts model calls, not side effects.** Since Phase 17
  an in-flight model call is aborted. A side-effect tool call already running
  completes (or times out), so its outcome is recorded rather than unknown.
- **Abandoned threads.** Python threads cannot be killed. A node thread
  abandoned at the run deadline runs until its call returns. It cannot write
  (I7, I20), and it starts no new call (I18). Since Phase 17 this applies
  only to attempts that register no aborter and do not end within the 0.5 s
  grace period; they are counted in `stagehand_calls_abandoned_total`.
- **Replay is re-execution.** A replay is a new run with new idempotency
  keys, so side effects happen again.
- **Repeated handoffs count as attempts.** A run handed off more than
  `max_deliveries` times during repeated graceful shutdowns is dead-lettered.
- **Single Postgres.** Every guarantee above assumes one primary with
  synchronous commit. Failover to an asynchronous replica can lose committed
  fences.
- **Redis durability is a deployment choice.** Without AOF, a Redis restart
  loses the stream. The outbox sweeper re-publishes runs from Postgres (queued
  runs, and orphaned running runs with `attempt_count > 0`).

## Failure scenarios covered by tests

All of these run on real Postgres and real Redis Streams unless noted.

| Scenario | Test |
|---|---|
| Duplicate delivery while the owner's lease is live | `test_duplicate_of_live_run_is_not_dead_lettered` |
| Duplicates racing to recover an orphan | `test_concurrent_recovery_admits_one_worker` |
| Worker dies inside the checkpoint transaction | `test_crash_during_checkpoint_persistence` |
| Stale worker attempts writes or a terminal update | `OwnershipMachine`, `test_stale_worker_cannot_write_after_takeover` |
| Cancellation while recovering | `test_cancellation_while_recovering` |
| Cancellation during a step (retrying provider) | `test_cancel_during_a_retrying_node_stops_further_provider_calls` |
| Lost queue publication | `test_outbox_sweeper_dispatches_unpublished_run` |
| Postgres unavailable at acquire | `test_postgres_outage_leaves_message_pending` (mocked at `acquire`) |
| Postgres statement error mid-run | `test_db_statement_error_mid_run_fails_the_run_cleanly` |
| Commit landed, response lost | `test_lost_commit_response_mid_run_leaves_run_recoverable` |
| Redis errors in the consume loop | `Worker.run` back-off (unit-level) |
| Parallel branches finishing after lease loss | `test_branches_completing_after_lease_loss_are_not_recorded` |
| Workflow edited mid-run | `test_recovery_uses_the_pinned_version_after_an_edit` |
| Poison run (started too often) | `test_run_attempted_too_often_is_dead_lettered` |
| Dead-letter replay | `test_replay_of_dead_lettered_run_is_admitted` (API) |
| Delayed provider responses after a timeout | `test_timeout_aborts_the_attempt_instead_of_abandoning_it`, `test_timed_out_abortable_call_is_stopped_and_charged_in_full` |
| Slow transactional side effect after its timeout | `test_transactional_side_effect_timeout_cannot_commit_later` |
