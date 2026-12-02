# Observability

## Metrics (Prometheus, no paid tooling)

- **API:** `GET /metrics`.
  - With `METRICS_TOKEN` set, scrapers must send
    `Authorization: Bearer <token>`.
  - Without it, the endpoint is open in development and returns **404** in
    production.
- **Worker:** each process serves `/metrics` on `WORKER_METRICS_PORT`
  (0 = off; use one port per process).

**Cardinality:** labels are bounded enums: HTTP route **templates**
(`/runs/{run_id}`), status classes, node types, providers and outcomes. Run,
user and invocation ids are never labels (enforced by a test).

| Metric | Source | Meaning |
|---|---|---|
| `stagehand_api_requests_total{method,route,status_class}` / `_request_duration_seconds` | API middleware | request counts and latency |
| `stagehand_runs{status}`, `stagehand_queue{kind=length,pending,lag,dead_letters}` | API scrape-time collector | run states, stream depth, consumer lag, DLQ size |
| `stagehand_worker_runs_total{outcome}`, `stagehand_run_duration_seconds`, `stagehand_queue_wait_seconds` | worker | completion, duration, queue wait |
| `stagehand_node_executions_total{node_type,status}`, `stagehand_node_duration_seconds{node_type}` | trace events | step throughput and latency |
| `stagehand_model_calls_total{provider,outcome}`, `stagehand_model_latency_seconds{provider}`, `stagehand_model_tokens_total{direction}` | trace events | provider performance |
| `stagehand_retries_total{kind}`, `stagehand_provider_rate_limited_total{provider}` | trace events | retry pressure, 429s |
| `stagehand_budget_exceeded_total{kind}` | trace events | budget stops |
| `stagehand_run_recoveries_total`, `stagehand_lease_lost_total`, `stagehand_dead_letters_total`, `stagehand_queue_messages_total{outcome}` | worker | recovery and delivery health |
| `stagehand_checkpoint_reused_total`, `stagehand_tool_receipt_reused_total`, `stagehand_reconciliation_required_total`, `stagehand_nodes_skipped_total` | trace events | durability, idempotency, routing |
| `stagehand_worker_active_runs` | worker | current load |

Worker metrics are derived from trace events in one function
(`worker/metrics.py: observe_event`). Every path that emits an event is
therefore counted the same way.

## Operations dashboard

The `/ops` page in the web app polls `GET /ops/overview` every 10 s.

- **Global:**
  - queue saturation (active / admitted capacity), stream pending, DLQ;
  - live workers: each worker writes a TTL registry key
    `stagehand:workers:<id>` every 5 s.
- **Scoped to your workflows:**
  - run health: completed, failed, recovered, dead-lettered, needs
    reconciliation, budget stops;
  - p50/p95 end-to-end time and p95 queue wait;
  - hourly finished-run trend;
  - per-model calls, average and p95 latency, and tokens (from the configured
    trace store);
  - adaptive-routing statistics.

## Traces

**Schema.** One `TraceEvent` schema for every event type. Each event carries
`run_id`, `workflow_id`, `workflow_version_id`, `node_id`, a unique
`event_id`, and `metadata_json.seq`, a per-attempt emission order. Sensitive
fields are redacted before emission ([security.md](security.md)).

**Delivery paths:**

| Path | Latency | Guarantee |
|---|---|---|
| Redis list `run:<id>:events` (live stream, WebSocket) | immediate | every emitted event; expires `LIVE_EVENTS_TTL_SECONDS` (15 min) after a terminal event |
| ClickHouse `trace_events` or Postgres `trace_events_pg` (history, analytics) | batched (`TRACE_BATCH_SIZE` 100 / `TRACE_FLUSH_INTERVAL_MS` 500); terminal events flush at once | best effort; a hard crash can drop the unflushed buffer (≤ one interval) from history |

- **Postgres fallback.** Without ClickHouse, the worker writes traces to
  Postgres (`TRACE_PG_FALLBACK=true`). Before this phase it wrote nowhere, so
  diff, evaluation and routing feedback silently saw no events.
- **Retrieval** (`GET /runs/{id}/trace`) orders by `(timestamp, seq)`, which
  disambiguates parallel branches within one millisecond, and de-duplicates by
  `event_id`.
- **Postgres inserts** are idempotent (`ON CONFLICT DO NOTHING`).

**WebSocket reconnect.** The client counts the events it has received. After
an unexpected drop it reconnects with `?after=<count>` and gets exactly the
missing events. Backoff runs 0.5 s → 5 s over up to 6 attempts. The token is
sent as a subprotocol.

**Run state vs trace consistency** (not transactional):

- Run state and checkpoints in Postgres are the source of truth; they are
  written with fencing.
- Traces are a best-effort record.
- A run can complete while its last history batch is lost in a crash. The
  live list and the run row still show the outcome.
- A recovered run's trace contains events from both attempts: the dead
  attempt's partial events, then `run_recovered` and `checkpoint_reused`.

## Runbooks

[runbooks.md](runbooks.md) covers stuck runs, worker failures, expired leases,
queue saturation, database outages, provider failures, dead letters and
reconciliation.
