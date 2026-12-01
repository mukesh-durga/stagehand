# Durable Execution

How Stagehand keeps workflow runs correct when workers crash, stall, restart or
receive the same job twice.

## Delivery semantics (stated precisely)

- **Queue delivery is at-least-once.** A run's job can be delivered more than
  once (redelivery after a crash, re-dispatch by the outbox sweeper).
- **Run completion is deduplicated.** A run reaches a terminal state at most
  once: only the lease holder can write it, and a terminal run is never
  re-acquired. Duplicate deliveries are acknowledged without doing work.
- **Steps are at-least-once until checkpointed.** A step whose result was durably
  checkpointed is never re-executed. A step that was *in flight* when its worker
  died (result computed but not yet persisted) is executed again by the next
  owner. Side-effecting tools need idempotency for that case; see
  [tool-idempotency.md](tool-idempotency.md).
- This is **not exactly-once execution**. It is at-least-once delivery plus
  deduplication (leases) plus checkpoint reuse.

## Components

```
API ──(1) INSERT run status=queued, dispatched_at=NULL, COMMIT
    ──(2) XADD stream:workflow_runs {job}
    ──(3) UPDATE dispatched_at=now()

Worker ──XREADGROUP (group stagehand-workers)──► message
       ──acquire lease (conditional UPDATE, fencing_token+1)
       ──execute steps; checkpoint each step (fenced writes)
       ──heartbeat thread: renew lease + XCLAIM-touch message
       ──terminal state (fenced) ──► XACK

Sweeper (inside every worker, one at a time via Redis lock):
       queued & never dispatched     ──► XADD
       queued & dispatched long ago  ──► XADD (message may be lost)
       running & lease expired       ──► XADD (orphan recovery)
XAUTOCLAIM (inside every worker): pending messages idle > visibility timeout
```

### Run state machine

`apps/worker/worker/engine/run_state.py`

| From | To |
|---|---|
| queued | running, cancelled, dead_lettered |
| running | running (lease takeover), completed, failed, cancelled, dead_lettered, needs_reconciliation |
| needs_reconciliation | queued, failed, cancelled |
| completed / failed / cancelled / dead_lettered | — (terminal) |

Every transition is a conditional `UPDATE ... WHERE status IN (legal sources)`.

### Leases and fencing

`apps/worker/worker/engine/run_store.py`

- **Acquire:** a single `UPDATE workflow_runs ... WHERE status='queued' OR
  (status='running' AND lease expired) RETURNING fencing_token`. It increments
  `fencing_token` and `attempt_count`. When several workers race, exactly one
  wins (tested with 8 concurrent sessions).
- **Fenced writes:** every checkpoint, budget update and terminal transition
  runs in one transaction. That transaction first locks the run row with
  `SELECT ... FOR UPDATE WHERE lease_owner=? AND fencing_token=? AND
  status='running'`. A stale worker finds no row, rolls back and raises
  `LeaseLostError`. The takeover `UPDATE` needs the same row lock, so a stale
  worker cannot commit after a newer owner has acquired the run.
- **Heartbeat:** every `HEARTBEAT_INTERVAL_SECONDS` (10 s), the worker renews
  the lease (`LEASE_TTL_SECONDS`, 30 s) from a separate DB session. It also
  `XCLAIM`s its own message to reset the message's idle time. If a renewal is
  refused, the lease is marked lost and the run stops at the next step.
- **Clock:** lease times use Postgres `clock_timestamp()`, not `now()`, which is
  fixed at transaction start.

### Step checkpoints

The `node_executions` table (migration 0012) has one row per `(run_id,
node_id)`, unique. Each row holds:

- status and the logical `invocation_id` (`run_id:node_id`, with no attempt
  number);
- `attempt_count` and `attempts_json`, the history: worker, fencing token,
  start and end time, status, error;
- input, output and dependencies;
- usage (tokens, cost) and latency;
- the owning worker and fencing token.

On recovery, the worker loads the run's **pinned** `workflow_version_id` and
reuses every `completed` checkpoint. It emits `checkpoint_reused`, not
`node_started`, for each one. A checkpoint left `running` by a dead worker is
closed as `interrupted`, and the step runs again.

### Budget across crashes

Each budget reservation is written to `workflow_runs.budget_json` (fenced)
before the provider call starts; settlements are not written separately but
ride on the next checkpoint write. (Audit A-DX-2 found that a checkpoint
write carrying an older snapshot could overwrite a newer reservation under
parallel branches; fixed in Phase 15.) A recovering worker rebuilds the
ledger from `consumed + reserved`, so spend that was in flight when the
previous owner died is charged conservatively.

### Outbox (dispatch recovery)

The `workflow_runs` table is the outbox. The API commits the run before it
publishes the job, then stamps `dispatched_at`. If `XADD` fails, the API still
returns `201` with `status=queued` and `dispatched_at=null`, and the sweeper
publishes the run later (`DISPATCH_GRACE_SECONDS`, 10 s). Orphan recovery only
applies to runs acquired under the lease system (`attempt_count > 0`).
Pre-upgrade rows stuck in `running` are left for an operator
([runbooks.md](runbooks.md)).

### Dead letters

Poison detection is based on the **run**, not on the message (Phase 15,
audit A-DX-3). Delivery counts are per message, so a duplicate that kept
being reclaimed used to dead-letter a live or recoverable run.

- **The run has been started more than `MAX_DELIVERIES` times (5) without
  finishing:** the worker that acquires it next dead-letters it, fenced. It
  emits a terminal live event and moves the message to
  `stream:workflow_runs:dlq`.
- **The message was delivered more than `MAX_DELIVERIES` times:**
  - if the run is finished, paused, or owned by a live lease, the message is
    a duplicate and is acknowledged;
  - if the run was never acquired, the message itself cannot be processed and
    is dead-lettered (conditional SQL);
  - otherwise the worker acquires the run and recovers it.
- **Unparseable payloads** go straight to the DLQ.

The formal invariants and their limits are in
[runtime-guarantees.md](runtime-guarantees.md).

### Graceful shutdown

On SIGTERM or SIGINT the worker stops reading new messages. The in-flight run
continues for up to `SHUTDOWN_GRACE_SECONDS` (20 s). After that it stops at the
next step boundary, after the last step's checkpoint. The worker then expires
its own lease, publishes a fresh message and acknowledges the old one, so
another worker resumes immediately instead of waiting for the visibility
timeout.

## Failure matrix (each row is an automated test)

`apps/worker/tests/test_durable.py` uses real local Redis and Postgres. Process
death is simulated with `InjectedCrash`, a `BaseException` that skips all
handlers, so nothing is acknowledged or released.

| Failure point | Expected behavior | Test |
|---|---|---|
| Before job publication (XADD fails) | Run stays `queued`, `dispatched_at=null`; sweeper publishes it | `test_xadd_failure_leaves_run_queued_for_sweeper` (API), `test_outbox_sweeper_dispatches_unpublished_run` |
| After publication, before execution | Message pending → reclaimed by another worker | `test_crash_after_acquire_is_recovered` |
| Immediately after acquiring | Lease expires → second worker acquires (token 2), completes | `test_crash_after_acquire_is_recovered` |
| During a model call | In-flight reservation persisted; new owner charges it | `test_crash_during_model_call_charges_inflight_reservation` |
| After model response, before checkpoint | That step alone re-executes; earlier steps reused | `test_crash_after_model_response_before_checkpoint_reexecutes_that_step_only` |
| After checkpoint | Completed steps reused, no re-execution | `test_crash_after_checkpoint_reuses_completed_steps` |
| Before final completion | All steps reused; run completes | `test_crash_before_completion_reuses_every_step` |
| After completion, before ack | Redelivery acknowledged as duplicate; nothing re-runs | `test_crash_after_completion_before_ack_is_deduplicated` |
| Lease expiration (stalled worker) | Stale writes rejected; new owner's result preserved | `test_stale_worker_cannot_write_after_takeover` |
| Long step > lease TTL | Heartbeat keeps ownership; contender refused | `test_heartbeat_keeps_long_run_owned` |
| Duplicate delivery | One execution; duplicate acknowledged | `test_duplicate_delivery_does_not_reexecute` |
| Concurrent acquisition | Exactly one of 8 racing workers wins | `test_concurrent_acquire_admits_exactly_one` |
| Postgres interruption | Message left pending for retry | `test_postgres_outage_leaves_message_pending` |
| Redis interruption | Worker backs off and continues | `test_redis_outage_is_survived`, `test_worker_survives_redis_errors` |
| Graceful shutdown | Handoff at step boundary; next worker resumes at once | `test_graceful_shutdown_hands_off_at_step_boundary` |
| Poison / invalid messages | Dead-lettered after max deliveries / immediately | `test_poison_message_is_dead_lettered`, `test_invalid_payload_is_dead_lettered` |
| Orphaned running run, message lost | Sweeper re-publishes; recovered | `test_outbox_sweeper_redispatches_orphaned_running_run` |

The fencing test was checked by mutation: removing the `fencing_token` /
`lease_owner` predicates from the fence query makes
`test_stale_worker_cannot_write_after_takeover` fail.

## Known limitations

- **Visibility timeout and heartbeats.** A worker whose heartbeat thread stalls
  for longer than `VISIBILITY_TIMEOUT_MS` can have its message reclaimed while
  its lease is still valid. The reclaiming worker then leaves the message
  pending (`lease_held`) until the lease expires. This is correct but adds
  latency.
- **Abandoned threads.** A timed-out provider call keeps running in an abandoned
  thread, because Python cannot kill threads. Its settlement is ignored once the
  run is finalized.
- **Single Redis.** Without Redis persistence (AOF), a Redis restart loses
  pending messages. The sweeper re-dispatches queued and orphaned runs from
  Postgres after `REDISPATCH_AFTER_SECONDS`, so runs are delayed, not lost.
- **Trace events.** Trace events from a crashed attempt remain in the trace.
  The recovered attempt appends `run_recovered` and `checkpoint_reused`.
