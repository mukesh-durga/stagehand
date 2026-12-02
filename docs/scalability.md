# Scalability and sustained reliability (Phase 24)

How Stagehand behaves under arriving load: where it saturates on this laptop,
what limits it, and whether its guarantees still hold under sustained load,
repeated worker deaths, duplicate delivery, cancellations and provider stalls.

> **Scope.** These are measurements of one laptop, with mock inference and
> local processes. They locate bottlenecks and check correctness under load.
> They are **not** production capacity figures, and nothing here should be
> quoted as such.

## Harness

`apps/worker/benchmarks/soak.py`.

**What it does differently from `infra_bench.py`.**

- `infra_bench.py` inserts a fixed batch straight into Postgres.
- `soak.py` makes runs **arrive over time through the real API**. An open-loop
  Poisson process POSTs `/workflows/{id}/run`.
  - So admission control, the transactional outbox, the Redis stream, leases,
    heartbeats, checkpoints and both trace paths are all on the path.
  - Open loop means the arrival schedule never waits for completions.
  - Client-side lag (actual send time minus scheduled arrival) is recorded, so
    a saturated server shows up as growing lag, not as a hidden plateau.

**Workload classes** (all mock inference: 50 ± 20 ms per call):

| Class | Shape | Approx. duration alone |
|---|---|---|
| short | input → agent → output | 70 ms |
| large | 12 sequential agents | 0.7 s |
| parallel | 6 agents in parallel → join (`max_concurrency` 6) | 0.15 s |
| side_effect | agent → `mock_create_ticket` → agent | 0.13 s |
| long | two slow, abortable calls (`mockDelayMs` 4000 + 2000) | 6 s |
| storm | a call that stalls 1.5 s against a 400 ms timeout → retry → fallback | 1–5 s |

**Faults it can inject:**

- SIGKILL of a random worker every N s, with a replacement 3 s later;
- re-publishing a share of jobs to the stream (duplicate delivery);
- cancelling long/storm runs 0.5–2.5 s after submission;
- a provider stall window, during which all arrivals are `storm` runs.

**1 Hz sampler:**

- run states and queue depth;
- Redis stream length, pending entries, memory, key count;
- Postgres connections, lock waits by wait event and statement, commits and
  rollbacks, deadlocks, database and trace-table size;
- CPU and RSS of the worker, API and Postgres processes.

**Isolation** (nothing shared with the developer's stack or other projects):

| Resource | Used here | Why |
|---|---|---|
| Postgres | a throwaway native cluster (`initdb`, 127.0.0.1:5499, PG 14), deleted afterwards | the Colima VM that hosts the project containers has **2 vCPUs and 3 GiB shared with ~17 other containers** (Veylattice, onboard). Load on it would affect them and measure the VM, not Stagehand |
| Redis | logical DB 12 of `stagehand-redis` (guarded flush) | Redis work is light; the only VM-resident component |
| API | 127.0.0.1:8013 | |
| Workers | N real `python -m worker.main` processes | |

The developer's database, Redis DB 0, ClickHouse, and the user's own Postgres
on 5432 were not touched.

**Defaults:** 4 workers × 4 runs each (16 run slots), 6 s leases.

```bash
cd apps/worker
.venv/bin/python benchmarks/soak.py --list
.venv/bin/python benchmarks/soak.py --experiment saturation --rates 120,160,200,260 --step-seconds 25
.venv/bin/python benchmarks/soak.py --experiment faults --rate 17
```

**Machine:** Apple M3 Pro (11 cores, 18 GB), Python 3.12, Postgres 14.15.
Host load average was 3–5 before the experiments started (other projects).

**Results:** `apps/worker/benchmarks/results/phase24/`, one JSON summary and
one gzipped 1 Hz timeline per experiment.

## Saturation: short runs (run creation path)

Short runs isolate the per-run overhead: one model call each.

**One API process, 4 × 4 workers** (`saturation_low`, `saturation_api1`):

| Offered (runs/s) | Completed/s | Client lag p50 | API submit p50 | Queue wait p99 | End-to-end p99 |
|---|---|---|---|---|---|
| 5–70 | tracks offered | < 4 ms | 9 ms | ≤ 23 ms | ≤ 104 ms |
| 120 | 121.8 | 0.9 ms | 16 ms | 35 ms | 106 ms |
| 160 | 155.6 | 0.9 s | 384 ms | 216 ms | 284 ms |
| 200 | 158.8 | 4.7 s | 377 ms | 220 ms | 287 ms |
| 260 | 156.9 | 16.3 s | 395 ms | 611 ms | 685 ms |

**Knee: about 155 runs/s.**

- Past it, completed throughput stays flat and client lag grows without bound,
  which is the backlog building in front of the API.
- The API process ran at about 100% of one core (mean 96%, max 109%).
- With 16 client threads instead of 64 the ceiling was the same, so the load
  generator is not the limit.

**Two API processes** (`--api-workers 2`):

| Offered | 1 API | 2 APIs, 4 slots | 2 APIs, 8 slots | 2 APIs, 8 slots, after fix |
|---|---|---|---|---|
| 160 | 155.6 | 167.6 | 159.2 | 165.3 |
| 200 | 158.8 | 180.0 | 172.8 | 202.1 |
| 240 / 260 | 156.9 (260) | **146.5** (260) | 185.8 (240) | 208.6 (240) |

What the 2-API runs showed:

- **A second API process raised the knee only to about 180 runs/s.**
- **Throughput then fell** (146 at 260 offered).
- Lock waits rose to 58 sessions, with up to 48 sessions idle in transaction.

### Bottleneck: the global admission lock (A-SC-2)

Waiting sessions sampled by wait event and statement during the 2-API sweep:

| Wait | Statement | Session-samples |
|---|---|---|
| `Lock:advisory` | `SELECT pg_advisory_xact_lock(7412031001)` | **4,533** |
| everything else | | < 10 |

**Why.** Admission serializes
count-then-insert with one transaction-scoped advisory lock, so two
concurrent requests can never both take the last slot.

- The lock is held from the `SELECT pg_advisory_xact_lock` through the counts,
  the insert and the commit.
- That is 6 database round trips, and inside a CPU-saturated Python process
  each round trip also waits to re-acquire the GIL.
- So the hold time grows with load, and more API processes make the convoy
  longer rather than shorter.
- `queue_wait` rises at saturation for the same reason. The run's `created_at`
  is the transaction start, so it includes the time spent waiting for this
  lock.

**Change (kept):** the three scope counts (global, per workflow, per user)
are now one statement.

- That makes 4 round trips under the lock instead of 6.
- The lock is still its own statement. Under READ COMMITTED a statement's
  snapshot is taken when it starts, so a count read in the statement that
  waited for the lock could miss the previous holder's committed run.
- `test_admission_is_atomic_under_concurrency` still passes, as do all
  admission, quota and replay tests.

**A/B, 2 API processes, 8 slots, 240 runs/s offered for 40 s, alternating:**

| | Completed/s | Advisory-lock wait samples |
|---|---|---|
| before, run 1 | 181.5 | 2,461 |
| after, run 1 | 201.7 | 1,909 |
| before, run 2 | 184.5 | 2,422 |
| after, run 2 | 214.0 | 1,888 |

That is a +10–16% ceiling in two pairs. It is a mitigation: the lock is still
the run-creation ceiling.

**Options not taken** (each trades a guarantee or adds machinery, and
nothing local needs more than ~200 runs/s of run creation):

- per-scope counter rows updated with a conditional `UPDATE … WHERE n < limit`;
- per-workflow locks, with a separately approximated global limit;
- admission tokens in Redis.

## Saturation: mixed workload (execution path)

`saturation_mixed`. Mix: 50% short, 15% large, 15% parallel, 15% side_effect,
5% long. 4 × 4 workers, 1 API.

| Offered | Completed/s | Queued at end | Queue wait p50 / p99 | End-to-end p99 |
|---|---|---|---|---|
| 10 | 10.0 | 0 | 4 ms / 16 ms | 6.0 s (long runs) |
| 20 | 18.2 | 0 | 4 ms / 21 ms | 6.0 s |
| 30 | 28.5 | 45 | 0.8 s / 2.3 s | 7.4 s |
| 40 | 32.8 | 312 | 4.9 s / 9.6 s | 12.9 s |
| 50 | 29.7 | 1,156 | 24 s / 37 s | 39 s |

**Knee: about 30 runs/s, and the limit is worker run slots, not CPU.**

- The mean slot occupancy of this mix is about 0.5 s per run (the 5% long runs
  contribute most), and 16 slots / 0.5 s ≈ 32 runs/s.
- Worker CPU averaged 32%, the API 11% and Postgres 15%.
- The long runs spend their slot waiting on the (mock) provider, which is what
  real model calls do too.

**Head-of-line blocking (A-SC-3).** There is one FIFO stream with no class
priority.

- Past the knee, a 70 ms run waits behind 6 s runs: short p99 was 36 s at 50/s
  offered.
- Admission limits bound how long anything can wait, but do not prioritise.

## Sustained load: 10 minutes

`sustained`: 17 runs/s mixed, about 55% of the mixed knee.

| Metric | Value |
|---|---|
| Runs | 10,422 submitted, 100% completed, 0 stuck, drained in 6 s |
| Throughput | 17.3 runs/s (tracked offered) |
| Queue wait | p50 4.3 ms, p99 45 ms |
| End-to-end p50 / p99 | short 67 / 136 ms; large 710 / 851 ms; parallel 143 / 216 ms; side_effect 129 / 182 ms; long 6.02 / 6.11 s |
| API submit p99 | 24 ms |
| Worker fairness | steps per worker 10,468 / 9,749 / 10,038 / 10,670 (Jain index 0.999) |
| Worker memory | RSS slope −0.2 MB/min (86 → 92 MB per worker; no growth) |
| Postgres | 679 commits/s, 0 deadlocks, 0 lock waits sampled, ≤ 26 connections |
| Trace storage | 226k rows, 136 MB (Postgres sink), ~13.6 KB per run |
| Redis stream | length ≤ 398, trimmed back to 16 (stream trimming holds) |
| Redis memory | **33 → 176 MB, linear: A-SC-1** (below) |
| CPU mean | workers 22%, API 8%, Postgres 11% (sum of processes; 100% = one core) |

### Redis growth (A-SC-1, fixed)

**What grew.** Redis held one `run:<id>:events` list per run, about 6–37 KB
each, with a 24 h TTL after the run ended.

**Why it matters.** Steady-state memory is about arrival rate × TTL × 14 KB.

- At 17 runs/s that is about 20 GB.
- Stagehand's Redis has no `maxmemory` (and `noeviction`), and lives in a VM
  with 3 GiB shared with other projects.
- So sustained load of this kind would have exhausted the VM in a few hours.

**Why it was safe to shorten.** The list is only needed for streaming and late
joins. When it is gone, the WebSocket ends with `end` (finished run) or
`stream_reset` (recreated list), and the client reads history from the trace
store. Phase 22 built and tested that path.

**Fix.** `LIVE_EVENTS_TTL_SECONDS`, default **15 minutes**, which bounds Redis
at about rate × 900 s × 14 KB (≈ 210 MB at 17 runs/s, ≈ 13 MB at 1 run/s).

**Verified under load.** The parallel experiment ran with a 60 s TTL. After
7,362 runs only 3,908 lists remained (≈ 60 s × the final 60 runs/s), every one
with a TTL ≤ 60 s and none without one.

**Recommendation for any shared deployment:** set `maxmemory` on Redis. With
`noeviction`, a full Redis refuses writes (visible errors) instead of being
killed by the host.

## Faults under load: 5 minutes

`faults`: 17 runs/s mixed. A worker was SIGKILLed every 30 s (9 kills), 10%
of jobs were re-published, long/storm runs were cancelled, and every arrival
from 120–180 s was a stalling-provider run.

| Check | Result |
|---|---|
| Terminal | **5,125 / 5,125 runs** reached a terminal state; 0 stuck; drained in 3 s |
| Outcomes | 4,888 completed, 237 cancelled (every cancel that arrived before completion: 241 requests, 4 answered 409 because the run had already finished) |
| Worker deaths | 20 runs recovered on attempt 2; 20 `run_recovered` events |
| Recovery latency (kill → first step of the new attempt) | p50 5.7 s, p99 6.8 s: the 6 s lease TTL, as designed |
| Duplicate delivery | 525 duplicate jobs published |
| Supported side effects | 607 side_effect runs completed → **607 tickets: exactly one per run, 0 duplicate keys, 0 completed runs without a ticket** |
| Provider stall | 835 retries, 810 fallbacks; storm runs completed in p50 3.6 s; their queue wait rose to p50 2.4 s (they hold slots while stalling) |
| Other classes during the storm | short p99 queue wait 0.9 s (vs 45 ms in the sustained run) |
| Fairness | Jain 0.996 across worker slots (a killed worker's slot restarts) |
| Postgres | 0 deadlocks, 0 lock waits sampled |

**Limits of this check.**

- The ticket check covers the supported, idempotent side effect
  (`mock_create_ticket`, which honours idempotency keys). It says nothing about
  arbitrary external systems.
- No exactly-once claim is made for those; see
  [tool-idempotency.md](tool-idempotency.md).

## Backpressure

`backpressure`. Mix: 70% short, 30% long, so capacity is about 8 runs/s with
16 slots. `MAX_INFLIGHT_RUNS=60`. Offered load: 0.5×, 2×, then 0.5× capacity.

| Phase | Offered | Refused (429) | Completed/s | Queue wait p99 |
|---|---|---|---|---|
| 0–60 s | 4/s | 0 | 3.98 | 25 ms |
| 60–150 s | 16/s | **497** | 8.67 (capacity) | 7.1 s (bounded) |
| 150–210 s | 4/s | 4 | 4.78 | 3.2 s, then back to ms |

- In-flight runs stayed at or below 60: 16 running plus at most 44 queued.
- The backlog cleared within about 15 s of the load dropping.
- 100% of admitted runs completed.
- Refusals carry `Retry-After`.

**Without the limit**, the same overload grows the queue without bound
(compare the mixed sweep at 50/s: 1,156 queued, 37 s waits).

## Parallel agent workload

`parallel`: 6-way fan-out plus join. Arrival steps were 20, 40, then 60 runs/s
for 60 s each, which is up to about 480 model calls/s.

| Offered | Completed/s | Queue wait p99 | End-to-end p50 / p99 |
|---|---|---|---|
| 20 | 20.5 | 13 ms | 144 / 204 ms |
| 40 | 40.2 | 43 ms | 148 / 271 ms |
| 60 | 61.9 | 111 ms | 162 / 356 ms |

- **No saturation at 60 runs/s.**
- Worker CPU mean was 95% (sum across 4 processes), Postgres 41%, 2,328
  commits/s, 0 deadlocks, Jain index 1.0.
- Trace cost is higher for this shape: about 21.8 KB per run (9 nodes).
- Worker RSS rose 89 → 143 MB per process as the rate tripled (more
  concurrent node threads). A 3-minute ramp cannot separate load from leak; the
  10-minute constant-rate run above showed no growth.

## Database contention, summarised

| Experiment | Commits/s | Deadlocks | Lock-wait sessions (mean / max) | Max connections |
|---|---|---|---|---|
| sustained (17/s mixed) | 679 | 0 | 0 / 0 | 26 |
| faults | 622 | 0 | 0 / 0 | 23 |
| parallel (to 60/s) | 2,328 | 0 | 0.02 / 1 | 32 |
| short runs, 1 API (to 260/s) | 3,078 | 0 | 13 / 25 | 49 |
| short runs, 2 APIs, 8 slots (to 280/s) | 3,681 | 0 | 43 / 57 (all advisory) | 98 |

- Below the run-creation knee the engine's own writes (leases, fenced
  checkpoints, heartbeats, trace batches) produced **no measurable lock
  contention**.
- `rollbacks` in the JSON are read-only sessions closed by SQLAlchemy, not
  failed writes.

## Resource notes

- **CPU** is per process group, summed: 100% means one core. `ps` reports a
  decaying average, so the maxima understate bursts.
- **Postgres RSS** sums every backend, and shared buffers are counted once per
  backend. Read it as an upper bound, not as memory use.
- **Trace storage:** 13–14 KB per mixed run and 22 KB per parallel run in the
  Postgres sink. Database size grew about 21 MB per 1,000 runs, all included.
- **Redis stream:** trimmed continuously. The maximum observed length was
  5,052 entries at 280 runs/s, and it returned to near zero after each
  experiment.

## Phase 28: queue lanes, the request gate and the admission lock

Same harness and host. Results: `apps/worker/benchmarks/results/phase28/`.
Each A/B alternated off and on so that slow drift on the host (load average
4–12 during these runs) hits both sides.

### Queue lanes (A-SC-3)

`saturation_mixed`, 25 → 35 → 45 runs/s for 40 s each, 4 workers × 4 slots.
The mix is 50% short, 15% large, 15% parallel, 15% side-effect, 5% long
(about 6 s each).

**First design, weighted round-robin 3:1: harmful, replaced.**

| | Throughput | Short-run queue wait p50 / p99 | Long-run queue wait p99 |
|---|---|---|---|
| lanes off, pair 1 | 30.4 runs/s | 1.6 s / 22.5 s | 22.1 s |
| WRR on, pair 1 | 23.4 runs/s | 6.3 s / 36.7 s | 7.8 s |
| lanes off, pair 2 | 30.0 runs/s | 2.6 s / 26.3 s | 25.9 s |
| WRR on, pair 2 | 20.6 runs/s | 18.2 s / 43.7 s | 7.0 s |

Why it failed:
- Long runs were 5% of arrivals but got 25% of pulls whenever both lanes had
  work.
- Each long run then held its slot about 80 times longer than a short run.
- Under saturation that is close to strict priority for the longest jobs.
  Slots filled with long runs, throughput fell by about 30%, and the short
  runs the change was meant to help waited longer.

**Replacement: short-first with aging and a long-slot cap.** A free slot
takes:
- the standard lane;
- the long lane when the standard lane is empty (borrowing);
- a long run ahead of the standard backlog once the oldest one has waited
  `LONG_LANE_MAX_WAIT_SECONDS` (10 s), while the worker runs fewer than
  `LONG_LANE_SLOTS` (1) long runs.

| | Throughput | Short-run queue wait p50 / p99 | Long-run queue wait p50 / p99 | All runs p99 | Stuck |
|---|---|---|---|---|---|
| lanes off, pair 1 | 29.6 runs/s | 4.9 s / 26.0 s | 5.0 s / 25.7 s | 26.0 s | 0 |
| **short-first, pair 1** | **35.9 runs/s** | **0.34 s / 3.1 s** | 4.1 s / 27.4 s | 24.3 s | 0 |
| lanes off, pair 2 | 29.9 runs/s | 2.7 s / 25.4 s | 2.7 s / 24.9 s | 25.4 s | 0 |
| **short-first, pair 2** | **34.9 runs/s** | **0.77 s / 4.4 s** | 9.2 s / 33.3 s | 29.4 s | 0 |

What it changes:
- Throughput rose by 17–21%.
- Short-run p99 queue wait fell from 25–26 s to 3–4 s.
- Every run completed in all four runs.
- **The cost falls on long runs.** Their p99 queue wait rose by 7–34%,
  and their median rose in pair 2.

Why long runs pay:
- Under contention, the cap allows at most 4 long runs at a time (1 per
  worker), which is about 0.7 long runs/s at 6 s each.
- At 45 runs/s offered, long runs arrive at about 2.25/s, so they queue
  until the standard lane drains.
- `LONG_LANE_MAX_WAIT_SECONDS` bounds when a long run becomes **eligible**
  to jump the backlog. It does not bound its total wait when long-run demand
  exceeds the capped capacity.
- A deployment with many long runs should raise `LONG_LANE_SLOTS`.

**Unit tests** (`apps/worker/tests/test_lanes.py`): short-first order,
borrowing, the aging jump and the slot cap, release on ack and on
dead-letter, and no starvation under a continuous standard backlog.

### Request gate (A-P27-1 follow-up)

`ConcurrencyLimitMiddleware` fixed a deadlock: a burst of requests could
exhaust the thread pool while the requests already holding database
connections waited for a thread. The question here is whether the gate costs
throughput.

`saturation`, 120/160/200 runs/s offered, 8 slots:

| | Run 1 | Run 2 |
|---|---|---|
| gate off | 109.5 runs/s | 129.2 runs/s |
| gate on | 130.1 runs/s | 98.5 runs/s |

The spread between repeats (±15%) is larger than any difference between the
two settings, so no throughput effect is detectable either way. The gate
stays because it prevents the deadlock.

### Admission lock: profiled, not redesigned

The advisory-lock admission (A-SC-2) still serializes run creation.
- Phase 24's profile: 4,533 wait samples on `pg_advisory_xact_lock`; ceiling
  about 205 runs/s with 2 API processes.
- The execution knee on this host is about 30 runs/s (mixed workload): run
  slots, not admission, bind first, by a factor of about 7.

The program allows a new admission design only if it keeps atomic capacity
enforcement **and** improves a relevant workload. No workload measured here
is limited by admission, so a redesign could only raise a run-creation
benchmark number. The decision stays as in Phase 24. The options not taken
are listed under A-SC-2 above.

## Saturation points on this machine

| Path | Knee | Limited by |
|---|---|---|
| Run creation, 1 API process | ~155 runs/s | API process CPU (GIL) plus the admission lock |
| Run creation, 2 API processes | ~180 → ~205 runs/s (after the fix) | global admission lock (A-SC-2) |
| Mixed execution, 16 run slots | ~30 runs/s (~35 with short-first lanes, Phase 28) | run slots held during provider calls |
| Parallel fan-out, 16 run slots | > 60 runs/s (not reached) | — |

**How execution capacity scales.** It scales with run slots (workers ×
`WORKER_MAX_CONCURRENT_RUNS`) until CPU or Postgres write throughput binds.
Neither bound within the slot counts tried here.

Real model calls are seconds long, not 50 ms, so with real providers the
slot limit and provider concurrency limits (`OPENAI_MAX_CONCURRENCY`,
`OLLAMA_MAX_CONCURRENCY`) bind long before any limit measured here.

## What these experiments do not show

- **Network effects.** Everything is on one host, so there is no network
  latency between API, Postgres and Redis.
- **Postgres configuration.** A native Postgres 14 cluster on the host stood in
  for the compose Postgres 16 container.
- **Real-provider behaviour.** Real providers add rate limits, variable
  latency and cost.
- **Duration.** The runs lasted minutes, not days. Slow leaks with periods
  longer than 10 minutes would not show.
- **Redis restarts and Postgres failover.** They were not exercised here, to
  avoid touching shared infrastructure; Phase 15 covers in-process fault
  injection.
