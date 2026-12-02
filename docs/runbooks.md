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
- **Before this release,** a heartbeat that ticked just after a run finished
  also logged `lease renewal refused; lease lost`, and dropped that run's
  `run_completed` event. This is fixed (Phase 26). A renewal refused because
  the run already ended under this lease is now silent.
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

## Redis memory growth

- **What lives in Redis:**
  - the run stream (trimmed);
  - the dead-letter stream (`DLQ_MAX_LEN`);
  - per-run live event lists, `run:{id}:events`, which expire after
    `LIVE_EVENTS_TTL_SECONDS` (default 900 s);
  - rate-limit counters.

  The durable trace lives in ClickHouse or Postgres, not in Redis.
- **Expected size:** about 14 KB per run while its live list exists (measured
  in Phase 24). At a steady 17 runs/s with the 15-minute TTL, that works out to
  roughly 200 MB of live lists (an estimate, not a measurement).
  Lower the TTL to shrink this; clients that reconnect later backfill from the
  trace store.
- **Check:**
  - `redis-cli INFO memory`;
  - `redis-cli --scan --pattern 'run:*:events' | wc -l`;
  - `redis-cli XLEN stream:workflow_runs`.
- **Production setting:** set `maxmemory` with `noeviction`. A full Redis then
  refuses writes with visible errors, and does not silently evict queue
  entries or get killed by the host. See [deployment.md](deployment.md).

## Run creation slow under load (admission)

- **Symptoms:**
  - `POST /workflows/{id}/run` latency rises while workers are idle;
  - Postgres shows sessions waiting on an advisory lock (`pg_stat_activity`,
    `wait_event_type = 'Lock'`, `wait_event = 'advisory'`).
- **Cause:** admission takes one global advisory lock per run creation, so the
  three capacity counts are consistent (A-SC-2). On the reference laptop this
  capped run creation near 155 runs/s per API process and about 205 runs/s
  with two.
- **Actions:**
  - add API processes only up to that ceiling;
  - batch-heavy producers should back off on 429 `Retry-After`.
  
  Raising the ceiling further needs a design change (sharded or
  token-bucket admission). It is not configuration.

## Connector failures (integrations)

Typed errors appear in the trace (`tool_failed`, `retry_scheduled`). The full
table is in [integrations.md](integrations.md#typed-errors).

| Error in trace | Meaning | Action |
|---|---|---|
| `IntegrationAuthError` | 401/403 from the target | Check the env var named by the connection's `auth.token_env`, and the target's token |
| `IntegrationRejectedError` / `NotFound` | 400/404/409/422 | The input or target state is wrong; not retried |
| `IntegrationUnavailableError`, `RateLimited`, `Deadline` | Not applied | Retried by the engine; persistent failures point at the target |
| `IntegrationTimeoutError`, `ServerError`, `ProtocolError` | **May have been applied** | Handled by the operation's safety class: keyed operations retry safely, lookup operations check first, others pause the run for reconciliation |
| `InFlightAttemptError` (a pause of a few seconds) | A lookup is waiting until an earlier attempt's deadline has passed (A-TL-7) | Normal. It waits about timeout + `INTEGRATION_CLOCK_SKEW_MS` |
| Worker refuses to start: `IntegrationConfigError` | Bad `INTEGRATIONS_FILE`, a host outside `INTEGRATION_ALLOWED_HOSTS`, plain http to a non-loopback host, or a missing secret | Fix the config; the worker never starts half-configured |
| Workflow save rejected: unknown tool | The connection's `allowed_owners` excludes this account, or the API's `TOOL_CATALOG_EXTRA` is stale | Regenerate it: `python -m worker.tools.export_catalog --integrations <file> --out <catalog.json>` |

## Webhook deliveries refused

- **401:** unknown endpoint, bad signature, timestamp outside
  `WEBHOOK_TOLERANCE_SECONDS`, or missing event id. The response is
  deliberately identical in every case.
  - Check the sender's clock.
  - Check that it signs `"<timestamp>.<raw body>"` with the **current**
    secret.
- **429:** admission is full. The delivery is not recorded, so the sender's
  retry works.
- **503 `webhooks_disabled`:** `WEBHOOK_SIGNING_KEY` is not set (production).
- **Rotate one endpoint's secret:** `POST /workflows/{id}/webhook` again. The
  old secret stops working at once.
- **Rotate `WEBHOOK_SIGNING_KEY`:** invalidates **every** endpoint secret.
  Each owner must re-enable to get a new one.
  - In development the key is derived from `JWT_SECRET_KEY`, so rotating
    that also invalidates the secrets.

## Sessions and credentials

- **Sign a user out everywhere:**
  `cd apps/api && .venv/bin/python -m app.cli revoke-sessions user@example.com`
- **Grant or remove admin:**
  `.venv/bin/python -m app.cli set-role user@example.com admin|user`
- **Rotate `JWT_SECRET_KEY`:**
  - every access token becomes invalid at once;
  - so does every CSRF token, which is an HMAC of the session id under this
    key. Refresh then fails with 403, and each user signs in again once;
  - in development, webhook secrets are derived from this key too;
  - restart all API processes together, because they must share the key.


## API answers 503 `server_busy` (Phase 27)

**Symptom.** Requests get `503 {"detail": {"error": "server_busy"}}` with
`Retry-After: 1`. The log says `request refused after 10.0s: all N slots
busy`.

**Cause.** More than `MAX_CONCURRENT_REQUESTS` HTTP requests (default: the
database pool, `DB_POOL_SIZE + DB_MAX_OVERFLOW`) were in flight for 10 s.
The gate exists because, without it, a burst larger than the pool deadlocked
the process: threads waited for connections that only threads could release
(audit A-P27-1).

**Do:**
- Add API processes or replicas.
- Find slow requests: `stagehand_api_request_duration_seconds` by route.
- Raise the pool and the gate together, staying within Postgres
  `max_connections` across all processes.

**Do not** set the gate above AnyIO's 40 threads or above the pool size.

## Long runs and short runs (queue lanes, Phase 28)

Runs of workflows whose recent completed runs took at least
`LONG_RUN_THRESHOLD_SECONDS` (median of the last 20; default 2 s) are queued
on `stream:workflow_runs:long`. Workers serve the standard lane first and
take from the long lane when the standard lane is empty. Under contention,
a long run goes ahead of the standard backlog once it has waited
`LONG_LANE_MAX_WAIT_SECONDS` (default 10), and only while the worker runs
fewer than `LONG_LANE_SLOTS` long runs (default 1 per worker).

- **Long runs wait too long:** raise `LONG_LANE_SLOTS` or lower
  `LONG_LANE_MAX_WAIT_SECONDS`.
- **Short runs wait behind long ones:** check `LONG_LANE_SLOTS` is small
  relative to `WORKER_MAX_CONCURRENT_RUNS`.

- `GET /ops/queue` (admin) reports both lanes under `stream.lanes`.
- `/metrics` sums them.
- A new workflow starts in the standard lane. It moves once its completed
  runs establish a median (cached 30 s per API process).
- **To turn lanes off,** set `RUN_LANES_ENABLED=false` on the API **and**
  the workers.
  - Messages already on the long lane are not read by a worker with lanes
    off.
  - Turn the API off first, wait for `stream.lanes.long.pending` and `lag`
    to reach 0, then turn the workers off.
- The dead-letter stream for long runs is `stream:workflow_runs:long:dlq`.
  The dead-letter recovery steps above apply with that key.

## ClickHouse restarts locally (A-SC-4)

**Symptom.** `stagehand-clickhouse` RestartCount grows. Its error log shows
`Memory limit (total) exceeded` in `MergeTreeBackgroundExecutor`.

**Cause found in Phase 28.** Leftover `system.metric_log` parts (about 1,400
columns, from before the Phase 26 config) were merged with all columns at
once, which needed more than the 2.55 GiB server limit. That limit was 90%
of a Docker VM shared with other containers.

**Fix in the repo:** `infra/clickhouse/config.d/low-memory.xml`:
- 1 GiB server cap;
- small caches;
- vertical merges for wide tables;
- 50 MB × 2 server logs.

After the fix, the stuck merge finished (6 parts → 1) and resident memory
fell from 505 to 252 MiB.

**Applying a config change** recreates only Stagehand's ClickHouse
container; its data volume is kept:

```bash
docker compose up -d --no-deps clickhouse
```

Start-test a changed file first with a throwaway container. A setting that
fails ClickHouse's start-up sanity check (for example a small
`background_pool_size`) makes the server restart-loop. This happened once
during Phase 28.
