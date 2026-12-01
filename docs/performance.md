# Performance Review (Phase 10)

Every change below came from a measured problem. Raw data is in
`apps/worker/benchmarks/results/`. Hardware: Apple M3 Pro, PostgreSQL 16 and
Redis 7 in local containers.

## PostgreSQL

**Method** (`apps/api/benchmarks/query_plans.py`):

- seed 2 owners, 500 workflows, 50,000 runs, 250,000 checkpoints, 150,000
  usage events and 300,000 trace rows;
- run `EXPLAIN (ANALYZE, BUFFERS)` on every hot query, taking the median of 3;
- delete the seed afterwards.

| Query | Before | After | Change |
|---|---|---|---|
| ops overview, owner, 24 h | 6.37 ms, **Seq Scan** `workflow_runs` | 0.58 ms, Bitmap Index Scan | volatile → stable time bound |
| provider stats, owner, 24 h | 6.01 ms | 1.86 ms, Index Scan `(workflow_id, event_type, timestamp)` | composite index + stable bound |
| usage summary, owner | 7.31 ms | 3.34 ms, Index Only Scan `(workflow_id, event_type)` | composite index; dropped a 3-value index that misled the planner |
| runs by workflow, newest 50 | 0.103 ms, Bitmap + Sort | 0.032 ms, Index Scan, no sort | `(workflow_id, created_at)` |
| runs by owner, newest 50 | 0.16 ms | 0.23 ms | unchanged plan (noise at sub-ms) |
| checkpoints / trace by run | 0.03 ms | 0.02 ms | already indexed |
| admission counts (global / workflow / user) | 0.06–0.15 ms | 0.04–0.14 ms | already indexed |
| outbox sweeper candidates | 0.30 ms | 0.15 ms | already indexed |

**Findings:**

1. **Volatile time bounds disable index range scans.** Analytics windows
   written as `clock_timestamp() - interval` forced sequential scans;
   `now()` (STABLE) lets the planner use the `created_at` and `timestamp`
   indexes. Lease and fencing SQL keeps `clock_timestamp()`, which correctness
   needs; those queries look rows up by primary key anyway.
2. **Migration 0016:**
   - adds three composite indexes for owner-scoped analytics;
   - drops the three single-column indexes they make redundant, plus
     `usage_events.event_type`, so write amplification doesn't grow.
3. **N+1 removed.** The workflow listing loaded each workflow's current version
   with its own query. It now batch-loads them in one query (test-enforced) and
   paginates in SQL (`limit`/`offset`).
4. **Bounded result sets:**
   - `/runs` takes `limit` (≤ 200) plus a keyset cursor `before=<created_at>`;
   - `/workflows` takes `limit` (≤ 500) and `offset`;
   - `/runs/{id}/trace` returns at most `limit` events (default 5,000) and sets
     `X-Trace-Truncated: <total>` when it cuts.
5. **Pool sizing.** `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` are configurable (API
   10/20, worker 10/10). Per worker process, connections ≈ concurrent runs ×
   (1 run session + 1 heartbeat) + trace sink + sweeper. Keep
   `WORKER_MAX_CONCURRENT_RUNS × 2 + 2` under pool + overflow.

## Runtime overhead (real worker processes, mock latency; 3 repetitions each)

| Configuration | Throughput (runs/s) |
|---|---|
| pre-upgrade worker, 1 process | 2.95 (2.92–3.01) |
| upgraded, Phase 5 | 2.51 ± 0.07 |
| upgraded, budget-settlement coalescing only | 2.51 ± 0.03 (**no measurable gain**) |
| upgraded, + no checkpoints for pure input/output steps | **2.67** (2.64–2.70) |
| pre-upgrade, 4 processes | 11.93 |
| upgraded, 4 processes (latest) | 10.24 (9.71–10.59) |

**What this shows:**

- The durable runtime's steady-state cost is now **about 9.5% with one worker**
  (down from about 15%) and **about 14% with four** (no measurable change).
  With four workers the single local Postgres instance, which handles every
  fenced commit, is the likely limit.
- **Coalescing budget writes didn't help.** The reservation is still written
  before each model call (crash safety); settlements now ride in the step's
  checkpoint transaction. This removed one write per call but made no
  measurable difference, so per-call budget writes were not the bottleneck.
- **Skipping checkpoints for pure steps did help.** `input` and `output` steps
  are deterministic and free, so recovery recomputes them. That saves 4 of
  about 16 commits per 3-agent run.

## Trace persistence

| Mode (2 workers, `linear3`) | Throughput (runs/s) | Δ vs no history store |
|---|---|---|
| no history store | 5.29 ± 0.04 | — |
| ClickHouse, synchronous per-event insert (Phase 5) | 4.00 ± 0.13 vs 5.17 | −23% |
| ClickHouse, **batched** (100 events / 500 ms, terminal flush) | 5.05 ± 0.14 | **−4.5%** |
| Postgres trace sink, batched | 4.19 ± 0.72 | −21% (shares Postgres with run state; high variance) |

**Recommendations:**

- Use ClickHouse for trace history whenever available.
- The Postgres fallback is for small or free deployments. It keeps traces
  correct, but it competes with run-state writes.

## Redis

- **Run stream retention.**
  - The sweeper trims the stream below
    `min(oldest pending id, group last-delivered id)`.
  - Everything below that floor was delivered **and** acknowledged.
    Unacknowledged entries and never-delivered entries are never trimmed (a
    test checks that pending entries stay reclaimable after trimming).
  - The DLQ is capped at about `DLQ_MAX_LEN` (10,000).
- **Live trace lists** (`run:<id>:events`) expire 24 h after a run's terminal
  event. History lives in the trace store.
- **Other keys:**
  - rate-limit counters expire after 120 s;
  - worker registry keys after 30 s;
  - the sweeper lock after one sweep interval.
- **Memory growth.**
  - Without trimming, the stream grew without bound (one entry per run
    dispatch).
  - Now it's bounded by in-flight and not-yet-trimmed work: one sweep interval
    of history.

## Frontend

- **Run page:** renders the first 300 trace events, with "Show all N events"
  on demand.
- **Builder live panel:** keeps the most recent 500 events.
- **WebSocket:** reconnects with offset catch-up (Phase 9).
- **Ops page:** polls every 10 s.

## Not optimized (no measured problem)

- ClickHouse schema and partitioning (monthly partitions, sorted by
  `(workflow_id, run_id, timestamp)`). This already matches the by-run and
  by-workflow access paths. A retention TTL is a deployment decision, not set
  here.
- Run-by-owner listing: 0.2 ms at 50k runs.
