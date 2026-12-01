# Operational Runbooks

**Where to look:**

- **Operations page** (`/ops`): queue saturation, live workers, run health,
  providers, routing.
- **`GET /ops/overview`**: the same data as JSON.
- **`GET /metrics`** (Prometheus): API endpoint, and each worker on
  `WORKER_METRICS_PORT`.
- **Run detail page**: budget, step checkpoints, side-effect receipts, trace.
- **Worker logs**: one line per queue message, with `worker=…`, `run=…`,
  `outcome=…`, `deliveries=…` and `reclaimed=…`.

`psql` below means
`docker exec -it stagehand-postgres psql -U stagehand -d stagehand`.

## Stuck run (status `running` for too long)

1. Check the run's lease:
   `SELECT status, lease_owner, lease_expires_at, last_heartbeat_at, attempt_count FROM workflow_runs WHERE id = '<run>';`
2. **The lease is fresh** (`lease_expires_at` in the future): a live worker
   owns the run. Check its logs and the run's latest trace events. A provider
   call may be slow; it is bounded by the node timeout and the run's
   `max_runtime_seconds`.
3. **The lease has expired:** the owner died. Recovery is automatic:
   - the pending queue message is reclaimed after `VISIBILITY_TIMEOUT_MS`;
   - or the outbox sweeper re-publishes an orphan within about
     `SWEEP_INTERVAL_SECONDS` once it's past `ORPHAN_GRACE_SECONDS`.
   Confirm at least one worker is live (`/ops/workers`).
4. **Pre-upgrade rows** (`attempt_count = 0`, no lease) are not auto-recovered.
   Re-queue or cancel deliberately:
   `UPDATE workflow_runs SET status='queued', dispatched_at=NULL WHERE id='<run>';`
   The sweeper dispatches it.
5. **To stop the run instead:** `POST /runs/<run>/cancel`. A running run stops
   at its next step boundary.

## Worker failures

- **Symptoms:** `/ops/workers` shrinks, `stagehand_queue{kind="pending"}`
  grows, runs pile up in `queued`.
- **Restart:** `cd apps/worker && .venv/bin/python -m worker.main`. Several
  processes can run side by side. Each gets a unique id, and the consumer group
  shares the work.
- **In-flight runs** of a dead worker resume on another worker once the lease
  expires (`LEASE_TTL_SECONDS`, 30 s). Completed steps are reused, so recovery
  usually takes lease TTL plus the reclaim interval.
- **Graceful stop:** use SIGTERM. The worker drains for up to
  `SHUTDOWN_GRACE_SECONDS`, then hands the run off at a step boundary. Avoid
  `kill -9` unless the worker is hung.

## Expired leases / lease-lost warnings

- **Log line:** `lease lost; stopping without writing`. The metric is
  `stagehand_lease_lost_total`.
- **Meaning:** the worker stalled past its lease (GC pause, CPU starvation, a
  DB stall delaying heartbeats), so another worker took over. The stale worker
  can't write: fencing rejects it. **No action is needed for correctness.**
- **If it happens often:**
  - raise `LEASE_TTL_SECONDS`, keeping `HEARTBEAT_INTERVAL_SECONDS` at about a
    third of it and `VISIBILITY_TIMEOUT_MS` above the TTL;
  - check host CPU saturation;
  - check Postgres latency.

## Queue saturation (HTTP 429 `queue_full`)

1. `/ops/overview` → `queue.capacity`: compare active runs to
   `MAX_INFLIGHT_RUNS`, and check the 429 `scope` (`global`, `workflow`,
   `user`).
2. **Too few workers:** add worker processes, or raise
   `WORKER_MAX_CONCURRENT_RUNS` for I/O-bound workloads.
3. **One tenant or workflow flooding:** the per-workflow and per-user caps
   already protect everyone else. Contact the owner, or cancel their runs.
4. **Workers healthy but slow:** check provider latency (`/ops` → Model
   providers) and `stagehand_provider_rate_limited_total`.
5. **Raise capacity** only if Postgres, Redis and the providers have headroom.

## Database connectivity failures

- **Workers:**
  - acquiring a run fails with `OperationalError` and returns `db_unavailable`;
  - the message stays pending and is retried after the visibility timeout;
  - heartbeats fail, so leases expire;
  - after Postgres returns, runs are reclaimed and resume from checkpoints.
- **API:** requests that touch Postgres return 500 with a `request_id`.
  `/health/db` reports the failure.
- **Actions:**
  - check `docker ps` / Postgres logs;
  - restore the database;
  - workers recover by themselves. No manual re-queueing is needed for runs
    that already had a lease.

## Provider failures

- **Transient errors and 429s** are retried with backoff, capped per call (5)
  and per run (`MAX_RETRIES_PER_RUN`). A 429 triggers a process-wide cooldown
  of `Retry-After`.
- **Persistent failures:** if a fallback model is configured, the agent uses
  it; otherwise the run fails (`termination_reason=node_failed`).
- **Ollama:**
  - `curl localhost:11434/api/version`;
  - `ollama list` (a missing model is a permanent `ModelNotAvailableError`;
    fix it with `ollama pull <model>`);
  - `OLLAMA_MAX_CONCURRENCY` bounds parallel generations.

## Dead-letter recovery

- **Inspect:** `docker exec stagehand-redis redis-cli XRANGE stream:workflow_runs:dlq - + COUNT 20`.
  Each entry has `original_id`, `reason` and `deliveries`.
- **Invalid payloads:** fix the producer.
- **Exceeded max deliveries** (the run became `dead_lettered`):
  1. find the root cause in the worker logs for that run id;
  2. to retry:
     `UPDATE workflow_runs SET status='queued', termination_reason=NULL, error_message=NULL, dispatched_at=NULL WHERE id='<run>';`
     The sweeper re-dispatches it, and completed checkpoints are still reused;
  3. trim the handled DLQ entries:
     `redis-cli XDEL stream:workflow_runs:dlq <id>`.

## Reconciliation-required tools

- **Symptoms:**
  - run status `needs_reconciliation`;
  - `stagehand_reconciliation_required_total` increases;
  - the run page shows **Side-effect receipts** with an "outcome unknown"
    badge.
- **Meaning:** a non-idempotent side effect (e.g.
  `mock_send_notification`) may or may not have happened: a crash mid-call, a
  lost response or a timeout. Stagehand refuses to guess.
- **Resolve:**
  1. check the target system for the effect, using the receipt's
     `idempotency_key` and input;
  2. click **It happened** (`outcome=succeeded`, the step reuses the result) or
     **It did not happen** (`outcome=failed`, the step may run again);
  3. click **Resume run**, or call `POST /runs/<id>/resume`.
- **To abandon instead:** `POST /runs/<id>/cancel`.
