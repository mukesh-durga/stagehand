# Performance Review (Phase 10; durability profile Phase 21)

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

## Durability overhead, profiled (Phase 21)

**Question.** Durable execution cost 9.5–14% throughput against the
pre-upgrade worker (table above). Where does that go, and what can be removed
without weakening a guarantee?

**Method.**
- **In-process profile** (`apps/worker/benchmarks/durability_profile.py`).
  - The real `Worker` path (lease, orchestrator, checkpoints, trace sinks,
    ack) is profiled against the same graph run by the bare orchestrator in
    memory.
  - Workload: `linear3` (input, three agent steps, output), mock model at a
    fixed 20 ms, 40 runs, one warm-up.
  - Counted: every SQL statement by kind and time, commits (DBAPI time), pool
    checkouts, every Redis command and round trip, `RunStore` calls, trace
    emits and flushes, CPU and RSS. A separate pass runs under cProfile.
  - "Before" is the previous commit, run from a git worktree against the same
    database, **interleaved** with "after", 3 rounds each.
- **Real processes** (`infra_bench.py`): legacy worker vs durable worker, 1
  and 4 processes, 48 runs at 100 ± 30 ms, 9 repetitions per tree (3 rounds,
  interleaved). Medians are reported because the host stalled during several
  repetitions of *both* trees: one stall froze every worker for 5 minutes.

### Where the time went (before; ms per 3-step run, one worker)

| Component | Count / run | ms / run |
|---|---|---|
| SQL statements (fences, checkpoints, budget, terminal) | 43 | ~30 |
| Commits (each a WAL flush) | 13 | ~10 |
| Live trace pushes (synchronous `RPUSH` in the run thread) | 18 | ~12 |
| Python and ORM CPU (durable minus in-memory) | — | ~13 |
| **Total durable overhead** (durable − in-memory) | — | **~65** |

Serialization is not a cost: cProfile puts pydantic and `json` encoding plus
redaction at under 1 ms per run. Time is spent waiting on Postgres and Redis
round trips (~0.7 ms each to the containerized database).

### Optimizations (each keeps the guarantee it touches)

| Change | What was redundant | Guarantee kept by | Effect (per run) |
|---|---|---|---|
| Live trace publisher thread (`LivePublisher`) | 18 synchronous Redis round trips on the run thread | one FIFO consumer (order per run), bounded buffer (10k; drops are counted and logged, as Redis errors already were), terminal events wait until pushed | trace emit time 11.6 → 1.9 ms |
| Fence folded into budget writes | `SELECT … FOR UPDATE` then `UPDATE` | the `UPDATE` carries the same ownership predicates and takes the same row lock; no row means a stale owner (`LeaseLostError`, tested) | −6 statements |
| Cancellation read by every fence | a separate `SELECT cancel_requested_at` at each step boundary (5/run) | each checkpointed step re-checks **atomically with its start**, under the row lock (stronger than before); the scheduler still reads while steps run (1 s wake-ups) | 5 → ≤1 reads |
| `get_run` as one query | `get` then `refresh` | `populate_existing` overwrites any stale copy | −1 statement |
| No step-row lookup on a first attempt | a `SELECT` that cannot find a row | the unique `(run_id, node_id)` constraint fails loudly if that is ever wrong; recovery attempts still look up (tested) | −3 statements |
| Multi-row Postgres trace insert | `executemany` = one round trip per event, in the run thread at the terminal flush | same rows, same `ON CONFLICT DO NOTHING`, one statement per ≤500 events (tested) | flush 12.7 → 6.7 ms |

### Results

In-process profile, mean of 3 interleaved rounds:

| Trace history sink | Before (ms/run) | After (ms/run) | Change | Durable overhead, before → after |
|---|---|---|---|---|
| none | 144.5 | 137.4 | −4.9% | 65.4 → 58.1 ms |
| Postgres fallback | 161.8 | 141.4 | **−12.6%** | 82.0 → 61.4 ms |

SQL statements went from 43 to 35 per run (44 to 36 with the Postgres sink).
Commits are unchanged at 13.

Real worker processes, median of 9 repetitions (runs/s):

| Scenario | Legacy | Durable before | Durable after | Overhead before → after |
|---|---|---|---|---|
| 1 process | 2.92 / 2.92 | 2.44 | **2.66** | −16.4% → **−8.9%** |
| 4 processes | 10.85 / 10.93 | 9.36 | **10.23** | −13.7% → **−6.4%** |

The legacy worker's code is identical in both trees and measured the same
(2.92 vs 2.92; 10.85 vs 10.93), so the environment was comparable. The
Postgres-trace scenarios (3 repetitions each) were too disturbed by stalls to
compare. The in-process profile is the evidence for the fallback.

### Other measurements

- **Lease renewal** (1 s heartbeat, 3.1 s runs): 3 renewals per run on the
  heartbeat thread (off the run path), p50 8 ms, p95 54 ms, plus one `XCLAIM`
  each. At the production interval (10 s) that is one small commit per active
  run every 10 s.
- **Connections:** a run uses one connection, plus one during a renewal. With
  4 concurrent runs per process the peak was 4. Pool sizing (above) holds.
- **Lock contention:** fences lock only their own run's row, so runs do not
  contend with each other by design. pg_locks was not sampled; the 4-process
  scaling (10.23 vs legacy 10.93) shows no contention effect beyond the
  per-run cost.
- **Memory:** peak RSS per worker process 79–90 MB (profile), unchanged.

### What remains, and why

About 58 ms per 3-step run on this laptop: 13 commits and ~35 statements,
each a round trip. The commits are the durable writes the guarantees are
built on:
- lease acquisition;
- the run's limits and budget;
- per step: the start record (before any external call, so a crash is
  attributable), the **budget reservation before each model call** (an
  interrupted call is charged in full, I25), and the checkpoint with its
  settlement;
- the terminal state with usage events.

Merging a step's start record into its first reservation would save one
commit per agent step. It was not done: it changes what recovery sees after
a crash between the two, and the expected saving (~3%) did not justify that
risk in this phase. `synchronous_commit` stays on: turning it off would make
"committed" not mean durable.

On real models (seconds per call) these ~20 ms per step are a small fraction
of run time. The overhead matters only for very fast steps.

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
- **Live trace lists** (`run:<id>:events`) expire `LIVE_EVENTS_TTL_SECONDS`
  (15 min; 24 h before Phase 24) after a run's terminal event. History lives
  in the trace store.
  - Phase 24 measured ~14 KB per run. At a sustained 17 runs/s the old 24 h
    TTL implied a ~20 GB Redis steady state; this Redis has no `maxmemory`,
    and the VM it runs in has 3 GiB. See [scalability.md](scalability.md).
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

Phase 22 audit: `apps/web/scripts/trace-scale.tsx`. Results are in
`apps/web/benchmarks/results/trace_scale.json`.

**Setup:**

- synthetic traces with 500 nodes in parallel waves of 25, and agent tool
  calls;
- Node 23 on an Apple M3 Pro, median of 5;
- rendering is measured with `renderToString`. That is markup generation
  only, not browser layout or paint, which were not measured.

| | 19.5k events | 99.5k events |
|---|---|---|
| Run page timeline, before ("show all": every row) | 248 ms, 19,502 rows, 8.3 MB markup | 1,333 ms, 99,502 rows, 43 MB |
| Run page timeline, after (paged, 200 rows) | **3.3 ms**, 200 rows, 91 KB | **2.5 ms**, 200 rows, 91 KB |
| Node lanes (500 nodes, 400 drawn) | 3.2 ms | 3.5 ms |
| Trace model: bulk load + fold | 18 ms | 94 ms |
| Trace model: live arrival, 50 events/frame, p99 per frame | 0.88 ms | 0.82 ms |
| Summary + explanations + gap check | 2.2 ms | 10.2 ms |
| Builder React renders, before (one per WebSocket message) | 19,502 | 99,502 |
| Builder React renders, after (one per frame) | **391** (41 change the canvas) | **1,991** (41 change the canvas) |
| Builder JS per update path, before / after | 3.1 ms / 22.8 ms | 5.6 ms / 110.7 ms |

**Reading the results:**

- **Builder JS cost went up.** The after path folds every model, tool, and
  agent event into node state; the old code ignored them. Spread over 391
  frames, that is 0.06 ms per frame.
- **The saving is in renders.** Each WebSocket message is its own task, so the
  old per-message `setState` calls could not be batched by React. Each one
  re-rendered the canvas. That React Flow render cost is the dominant browser
  cost, and it is not in this table.
- **Total live-arrival time grows faster than linearly.**
  - The log copies its array on each append, so React sees a new reference.
  - At 100k events: 299 ms in total, spread over about 2,000 frames.
- **Summary at 100k events.** It costs 10 ms per pass, so the run page
  recomputes it at most every 500 ms while live.

**Bounds that remain:**

- the builder live panel renders the newest 500 events;
- the run page timeline renders 200 rows per page;
- node lanes draw 400 nodes;
- history loads stop at 100,000 events, with a notice;
- the Ops page polls every 10 s.

### Redesigned frontend in a real browser (Phase 36)

`apps/web/e2e/perf.spec.ts`, run with `PERF=1`. Results:
`docs/release/evidence/frontend_perf.json`.

**Setup:**
- the production build served by `vite preview`, measured in Chrome on the
  same Apple M3 Pro;
- localhost, so there is **no network latency, no throttling and no CPU
  slowdown**. These are best-case numbers.

The same pages on a phone over a mobile network would be slower; that was
not measured.

**Bundle (code splitting).** Same source, built with and without
route-level `React.lazy`:

| | Entry JS | Entry JS gzip | CSS gzip | Loaded later |
|---|---|---|---|---|
| one bundle | 697.8 kB | 210.2 kB | 15.8 kB | — |
| **split** | **283.9 kB** | **89.9 kB** | 13.4 kB | React Flow and the trace model, 199.8 kB (64.9 kB gzip), only for the builder and the run debugger; one chunk per page (2–51 kB) |

The landing page now downloads 57% less JavaScript.

**Loads** (cold cache for `/` and `/signin`; the app pages are opened after
sign-in, so the shared entry chunk is cached and "JS" counts the page's own
chunks):

| Route | First contentful paint | Largest contentful paint | JS transferred (gzip) | Long tasks |
|---|---|---|---|---|
| `/` landing | 320 ms | 320 ms | 88 kB | 0 |
| `/signin` | not captured | not captured | 88 kB | 0 |
| `/dashboard` | 56 ms | 88 ms | 3 kB | 0 |
| `/runs/:id` debugger | 44 ms | 112 ms | 87 kB (React Flow chunk) | 0 |
| builder, 100 nodes (the API's limit) | 44 ms | 72 ms | 84 kB | 0 |

**Re-measured after the Vite 7 upgrade (Phase 64, 2026-12-03).** Entry JS
285.2 kB (92.5 kB gzip), CSS 18.2 kB gzip, React Flow and trace model
187.7 kB (61.3 kB gzip). The React Flow chunk is still only in the entry's
lazy-load map, not a static import. The Files page now fetches thumbnails as
they come within 300 px of the viewport (IntersectionObserver), not all at
mount. Load timings were not re-measured.

**Phase 64 review of earlier reports (2026-12-03).**

| Reported earlier | Finding tonight | Action |
|---|---|---|
| Node inspector 33 → 83 ms after the redesign | Caused by remounting the inspector per node for its slide-in; one sample; under 100 ms | None; not re-measured (machine under load) |
| Run debugger LCP 636 ms | Already explained: LCP tracks the `/runs/{id}` API response (308, 104, 140 ms on repeat loads) | None |
| Large trace rendering | Re-run of `npm run bench:trace-scale` at load average 8 (other projects active): show-all 226 ms / 1,353 ms (20k / 100k events), as before; paged list 8.5 / 5.0 ms and node lanes 7.4 / 7.0 ms, about 2x the committed 3.3 / 3.5 ms; call spans 6.6 / 36.5 ms (not measured before) | Not treated as a regression: the single-digit figures are within noise under that load. Evidence: `docs/upgrade/evidence/trace_scale_2026-12-03_under_load.json`. The committed `benchmarks/results/trace_scale.json` was not overwritten. |
| Multimodal previews | Every thumbnail was fetched at mount | Fetched within 300 px of the viewport |
| Large artifact lists | **Defect:** the Files page asked for one page and the API's default is 100, so files 101 to 1,000 (the per-user limit) were silently missing; the run-files picker had the same cap | "Load more files" pages in steps of 100; the picker asks for 500 (the API maximum). Thumbnails are lazy. Tests: `src/lib/api.artifacts.test.ts`, `e2e/multimodal.spec.ts` "Load more" (2 passed under the lock) |
| Provider settings page | One catalog, one credential list and one capability request on load; no polling | None |

- `vite-node` (used by the trace benchmark) stopped being installed when
  Vitest 4 dropped it. It is now a pinned dev dependency (5.3.0, Vite 7
  compatible) with `npm run bench:trace-scale`.

**Animation and interaction** (`requestAnimationFrame` intervals):

| | Frames | p50 | p95 | Max | Frames over 33 ms |
|---|---|---|---|---|---|
| Landing hero animation, 3 s | 180 | 16.7 ms | 16.7 ms | 17 ms | 0 |
| Panning the builder canvas with 100 nodes, 2.5 s | 151 | 16.7 ms | 16.7 ms | 17 ms | 0 |

Selecting a node, measured from click to the inspector panel being visible:
**33 ms**.

**How animations are kept cheap:**
- They are CSS only (transform and opacity) or SVG attribute changes; no
  animation library.
- The hero pauses when it is off screen (IntersectionObserver).
- Every animation stops under `prefers-reduced-motion`. A browser test
  asserts that no animation longer than 50 ms runs.
- Live trace rows animate when they mount, only while the run is live.
  A finished run's timeline renders without animation.

**Large traces.** The bounds above still apply: 200 timeline rows per page,
throttled derivation, at most 150 rows in the new model and tool tables, and
400 node lanes. The Phase 22 measurements were not repeated; the trace model
and timeline code did not change.

## Sustained load (Phase 24)

Saturation points, bottlenecks and sustained/fault runs are in
[scalability.md](scalability.md). Two changes came out of it:

- admission counts in one statement, +10–16% run-creation ceiling (A-SC-2);
- live-list TTL of 15 min instead of 24 h (A-SC-1).

## Not optimized (no measured problem)

- ClickHouse schema and partitioning (monthly partitions, sorted by
  `(workflow_id, run_id, timestamp)`). This already matches the by-run and
  by-workflow access paths. A retention TTL is a deployment decision, not set
  here.
- Run-by-owner listing: 0.2 ms at 50k runs.
