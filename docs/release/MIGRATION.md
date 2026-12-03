# Migrating an existing installation

How to upgrade from `main` (schema `0010_users`) or from Program I
(`runtime-hardening`, schema `0016_analytics_indexes`) to this release (schema
`0019_webhooks`).

Both paths were rehearsed by `scripts/upgrade_check.py`, which:

1. extracts the old version with `git archive`;
2. migrates and seeds an isolated database through the **old** API (and, with
   `--old-worker`, runs the old worker);
3. upgrades the database;
4. verifies the result through the **new** API and worker.

Results: [evidence/upgrade_from_main.json](evidence/upgrade_from_main.json),
[evidence/upgrade_from_program_i.json](evidence/upgrade_from_program_i.json).
Both passed.

## Before you start

1. **Back up Postgres** (`pg_dump`).
   - Downgrading drops the tables added since your version, and their rows.
   - ClickHouse and Redis do not need a backup for the upgrade:
     - the ClickHouse `trace_events` schema is unchanged;
     - Redis holds only queue and live data.
2. **Stop the API and every worker.** Upgrade them **together**. A new API
   publishes runs to the durable stream (`stream:workflow_runs`). An old
   worker reads the old list and would never see them.
3. **Let in-flight runs finish before stopping the workers.**
   - A run left `running` by a **Program I** worker has a lease. The new
     worker recovers it once the lease expires (`LEASE_TTL_SECONDS`,
     default 30 s).
   - A run left `running` by a **`main`** worker has no lease
     (`attempt_count = 0`) and is **never recovered automatically**.
     Re-queue or cancel it by hand ([runbooks.md](../runbooks.md#stuck-run-status-running-for-too-long)).
   - A run left `queued` is handled as in the next section.

## Schema changes (all additive)

| Revision | Adds | Note on upgrading |
|---|---|---|
| 0011 | run budget columns | none |
| 0012 | durable execution: leases, fencing, checkpoints, outbox fields | marks existing queued runs as already dispatched, see "Runs queued before the upgrade" |
| 0013 | `tool_receipts`, demo target tables | none |
| 0014 | run cancellation columns | none |
| 0015 | `workflows.owner_id` | **existing workflows have no owner and are invisible until claimed** |
| 0016 | owner-scoped analytics indexes | none |
| 0017 | `routing_decisions` | none |
| 0018 | `users.role`, `auth_sessions`, `refresh_tokens` | **every user must sign in again** |
| 0019 | `webhook_endpoints`, `webhook_deliveries` | none |
| 0020 | `artifacts`, `artifact_derived`, `artifact_chunks` (multimodal) | none |
| 0021 | `artifact_chunks.source`, `artifact_chunks.locator` | none |
| 0022 | `provider_credentials` (sealed personal provider keys) | none |
| 0023 | `quota_usage`, `quota_reservations` | none |
| 0024 | `trace_event_spill` (trace events held while ClickHouse is unavailable) | none |

## Steps

```bash
git checkout <this release>
cd apps/api && .venv/bin/pip install -e ".[dev]" && .venv/bin/alembic upgrade head
cd ../worker && .venv/bin/pip install -e ".[dev]"
```

Then:

1. **Update `.env`** (next section).
2. **Upgrading from `main` only: claim the workflows created before
   ownership existed.** Nothing is deleted, but until this step they are
   visible to nobody:
   ```bash
   cd apps/api
   .venv/bin/python ../../scripts/claim_orphans.py --email owner@example.com --dry-run
   .venv/bin/python ../../scripts/claim_orphans.py --email owner@example.com
   ```
3. **Grant the admin role to an operator account** if you need platform-wide
   views: the global part of the ops overview, and full tool-receipt
   details. The API cannot grant roles; only this CLI can:
   ```bash
   cd apps/api && .venv/bin/python -m app.cli set-role admin@example.com admin
   ```
4. **Start the API and the workers.** Check `GET /health`, `/health/db` and
   `/health/redis`.

## Runs queued before the upgrade (from `main` only)

`main` queued runs on a Redis list (`queue:workflow_runs`) that the new
worker does not consume. Migration 0012 marks those runs as already
dispatched.

- **Since Phase 28 (A-RC-4 fixed):** the outbox sweeper drains that list on
  its next pass (every `SWEEP_INTERVAL_SECONDS`, 15 s by default). It
  publishes each run that is still `queued` to the durable stream at once.
  Only the run id is taken from the old entry; the job is rebuilt from the
  database row.
- **Before Phase 28** these runs waited `REDISPATCH_AFTER_SECONDS` (300 s)
  first.
- **Safety net.** If a worker dies between popping an entry and publishing
  it, the run is still `queued`, and the 300 s re-dispatch picks it up.

## `.env` changes

Settings that need a decision. Everything else has a safe default; see
`.env.example`.

| Variable | Why |
|---|---|
| `JWT_SECRET_KEY` | Required when `APP_ENV=production`: random, at least 32 characters. The old example value `change-me` is refused in production. |
| `JWT_EXPIRES_MINUTES` | The access token now lives inside a revocable server session. The new default is **15**; `main`'s example used 1440. An old `.env` keeps 1440 until you change it. |
| `COOKIE_SECURE`, `COOKIE_SAMESITE` | Refresh cookies. `SAMESITE=none` requires secure cookies. |
| `MODEL_PROVIDER`, `OLLAMA_BASE_URL` | `mock` (default) or `ollama`. Plugin providers need `STAGEHAND_PLUGINS`. |
| `MAX_INFLIGHT_RUNS`, `MAX_ACTIVE_RUNS_PER_WORKFLOW`, `MAX_ACTIVE_RUNS_PER_USER` | Admission limits. When a limit is full, the API returns 429 with `Retry-After`. |
| `RATE_LIMIT_*`, `TRUST_PROXY_HEADERS`, `TRUSTED_PROXY_HOPS` | Set the proxy values only behind a proxy you control. |
| `METRICS_TOKEN` | Protects `/metrics`. |
| `WEBHOOK_SIGNING_KEY` | Needed only to enable inbound webhooks. Rotating it invalidates every endpoint secret. |
| `INTEGRATIONS_FILE`, `INTEGRATION_ALLOWED_HOSTS`, `TOOL_CATALOG_EXTRA`, `STAGEHAND_PLUGINS` | Optional connectors and plugins; see [docs/integrations.md](../integrations.md). |
| `LIVE_EVENTS_TTL_SECONDS` | Expiry of Redis live trace lists. Default 900. |
| `INTEGRATION_ALLOWED_PRIVATE_CIDRS` | Program III. Connectors refuse private addresses unless their range is listed here. Metadata, link-local and reserved addresses are always refused. Set it if a connector targets an internal host. |
| `MAX_CONCURRENT_REQUESTS` | Program III. Caps the HTTP requests in flight, so a burst cannot deadlock the thread pool against the DB pool. `0` (the default) means `DB_POOL_SIZE + DB_MAX_OVERFLOW`. |
| `RUN_LANES_ENABLED`, `LONG_RUN_THRESHOLD_SECONDS`, `LONG_LANE_MAX_WAIT_SECONDS`, `LONG_LANE_SLOTS` | Program III, worker. Short-first queue lanes; set `RUN_LANES_ENABLED=false` for the single FIFO stream. The API and worker must agree, because the API picks the lane. See [runbooks.md](../runbooks.md). |

A blank value in `.env` (`KEY=`) now means "use the default". Before this
release, a blank boolean stopped the API from starting.

## Personal provider keys sealed before the overnight hardening

Credentials are now sealed with their endpoint bound into the associated data
(v2). OpenAI, Anthropic and Gemini credentials saved earlier keep working.
**OpenAI-compatible credentials saved earlier must be saved again**: the
worker refuses them with "save the key again". See
[docs/multimodal/security.md](../multimodal/security.md).

## Rolling back

```bash
cd apps/api && .venv/bin/alembic downgrade <your old revision>   # 0016_analytics_indexes or 0010_users
```

**Since Phase 28 a downgrade refuses to delete data.** If any table or column
it would drop holds data, it stops with the list of what would be lost.
Alembic runs the whole downgrade in one transaction, so the schema and data
are left as they were. To proceed after taking a backup:

```bash
STAGEHAND_ALLOW_DESTRUCTIVE_DOWNGRADE=1 .venv/bin/alembic downgrade <revision>
```

Empty tables are dropped without asking, so rolling back a fresh database
still works. Tested in `tests/test_migrations.py` with real data in a scratch
database.

### What each downgrade deletes

The source of truth is `DESTRUCTIVE_DOWNGRADES` in
`apps/api/app/db/migration_guard.py`.

| Downgrading below | Deletes |
|---|---|
| 0024_trace_event_spill | `trace_event_spill` (trace events not yet drained back to ClickHouse) |
| 0023_quotas | `quota_usage`, `quota_reservations` |
| 0022_provider_credentials | `provider_credentials` (users must add their keys again) |
| 0021_chunk_locators | `artifact_chunks.source`, `artifact_chunks.locator` |
| 0020_artifacts | `artifacts`, `artifact_derived`, `artifact_chunks` (uploaded-file records; the files stay on disk) |
| 0019_webhooks | `webhook_endpoints`, `webhook_deliveries` |
| 0018_auth_sessions | `auth_sessions`, `refresh_tokens`, `users.role` (admins become users) |
| 0017_routing_decisions | `routing_decisions` (the adaptive router's history) |
| 0016_analytics_indexes | nothing (indexes only) |
| 0015_workflow_ownership | `workflows.owner_id` (ownership) |
| 0014_run_cancellation | `workflow_runs.cancel_requested_at` |
| 0013_tool_receipts | `tool_receipts`, `mock_tickets`, `mock_notifications` (side-effect receipts) |
| 0012_durable_execution | `node_executions` (checkpoints), lease and dispatch columns |
| 0011_run_budget | `workflow_runs.budget_json`, `run_config_json`, `termination_reason` |
| 0010 and below | users, trace fallback, usage, templates, routing stats, evals, runs, workflows |

Then redeploy the old code. A rollback is lossy:

- **Rows in the dropped tables are lost.** These are sessions, webhooks,
  routing decisions, tool receipts and run checkpoints, depending on how far
  you go back.
- **Going below 0013 drops unresolved side-effect receipts.** Resolve
  `needs_reconciliation` runs first.
- **Going below 0015 drops workflow ownership.**
- **A run in flight at rollback time is not resumed** by the old worker.

Restore the backup if you need that data.

## What the rehearsal did not cover

- **Real production data volumes.** It used one account, one workflow and a
  few runs, so migration duration on large tables is unmeasured. 0012
  and 0016 create indexes without `CONCURRENTLY`; expect write locks on large
  `workflow_runs` / `trace_events_pg` / `usage_events` tables while it runs.
- **A rolling upgrade with old and new workers mixed.** This is unsupported;
  upgrade them together.
