# Experiments

Index:

1. [Infrastructure benchmarks](#infrastructure-benchmarks-real-worker-processes-mock-llm-workload):
   real worker processes, mock LLM latency (Phase 5).
2. [Local-model routing evaluation](#local-model-routing-evaluation-real-inference):
   real Ollama inference (Phase 6).
3. [Adaptive Model-Routing Benchmark (Milestone 15)](#adaptive-model-routing-benchmark-milestone-15).
   **SIMULATED**: modeled quality and latency, kept for history.

---

## Infrastructure benchmarks (real worker processes, mock LLM workload)

**What this measures:** the orchestration runtime (queueing, leases,
checkpoints, scheduling, recovery) using real worker **processes**, real
Redis and real Postgres. Model calls use the **mock provider** with seeded
latency (`MOCK_LATENCY_MS` ± `MOCK_LATENCY_JITTER_MS`, `MOCK_SEED=7`). **No LLM
is called.** The workload is dominated by waiting on mock latency, so worker
scaling here is close to the I/O-bound best case and is not a statement about
CPU-bound or real-provider capacity.

**Reproduce** (from `apps/worker`, with infrastructure up):

```bash
.venv/bin/python benchmarks/infra_bench.py --profile smoke   # ~1 min regression check
.venv/bin/python benchmarks/infra_bench.py --profile full    # ~15 min matrix
(cd ../api && .venv/bin/python benchmarks/admission_bench.py --capacity 20 --requests 80 --threads 40)
```

**Raw data:**

- `apps/worker/benchmarks/results/infra-full-20261201T131229Z.json`: every
  repetition, environment, git SHA (`a9d0cc9` plus uncommitted Phase 5/6
  changes, flagged `git_dirty_apps: true`), and scenario configs;
- `admission-20261201.json`.

**Hardware and stack:** Apple M3 Pro (11 cores), 18 GB RAM, macOS 26.5.1,
Python 3.12.2, Redis 7.4.12, PostgreSQL 16.16, all on one laptop (containers
via Colima).

**Metrics** come from database timestamps:

- queue wait = `started_at − created_at`;
- end-to-end = `completed_at − created_at`;
- throughput = completed runs ÷ (last completion − first creation).

Values are mean ± standard deviation over 3 repetitions (2 for `burst-100`).
CPU and RSS are summed over worker processes, sampled with `ps` every 0.5 s.

**Default workload:**

- `linear3`: three sequential agent steps, 100 ± 30 ms each;
- 48 runs per repetition;
- each worker handles one run at a time unless stated otherwise;
- ClickHouse trace persistence off, except in the tracing comparison.

### Worker scaling (`linear3`, 48 runs)

| Workers | Throughput (runs/s) | p50 e2e (ms) | p95 e2e (ms) | p99 e2e (ms) | Peak RSS (MB) |
|---|---|---|---|---|---|
| 1 | 2.26 ± 0.32 | 12,058 | 20,569 | 21,306 | 84 |
| 2 | 5.07 ± 0.14 | 4,983 | 9,031 | 9,396 | 165 |
| 4 | 10.17 ± 0.27 | 2,550 | 4,616 | 4,713 | 335 |
| 8 | 18.30 ± 0.25 | 1,494 | 2,496 | 2,601 | 720 |
| 1 process × 4 run slots | 8.13 ± 1.13 | 3,291 | 5,816 | 5,949 | 82 |

- **Scaling.** Throughput grows roughly linearly from 1 to 8 workers *on this
  I/O-bound workload*.
- **Threads vs processes.** Four run slots in one process reach about 80% of
  four processes' throughput at about a quarter of the memory.
- **Where latency comes from.** End-to-end latency is mostly queue wait
  (48 runs enqueued at once).

### Before vs after: the pre-upgrade worker (`591f9d1`) on the same workload

The baseline is the **actual pre-upgrade worker** (BLPOP list queue, sequential
engine), extracted with `git archive`. The same mock latency is injected by
`benchmarks/legacy_worker.py`.

| Config | Engine | Throughput (runs/s) | p95 e2e (ms) |
|---|---|---|---|
| 1 worker | pre-upgrade | 2.87 ± 0.01 | 15,889 |
| 1 worker | current | 2.51 ± 0.07 | 18,164 |
| 4 workers | pre-upgrade | 11.54 ± 0.23 | 3,962 |
| 4 workers | current | 10.38 ± 0.29 | 4,490 |

**The durable runtime is about 10–13% slower in steady state.** It adds
several fenced Postgres writes per model call:

- step checkpoints;
- budget reservation and settlement persistence;
- lease heartbeats.

That cost buys the fault-tolerance results below. It is a Phase 10
optimization target.

### Parallel branches (`fanout4`: 4 independent agents of 150 ± 30 ms, 24 runs, 1 worker)

| Per-run concurrency | Throughput (runs/s) | p50 e2e (ms) | p95 e2e (ms) |
|---|---|---|---|
| 1 (sequential) | 1.36 ± 0.02 | 9,364 | 16,795 |
| 4 (parallel) | 4.44 ± 0.04 | 2,875 | 5,146 |

**3.3× throughput from branch parallelism** within one worker process.

### Burst (100 runs at once, 8 workers × 4 run slots)

**46.7 ± 0.3 runs/s**, p95 end-to-end 1,997 ms, 100% completed (2
repetitions). Summed worker CPU averaged about 105% of one core.

### Trace persistence cost (2 workers, `linear3`)

| ClickHouse insert per event | Throughput (runs/s) | p95 e2e (ms) |
|---|---|---|
| off | 5.17 ± 0.04 | 8,839 |
| on (synchronous, one HTTP insert per event) | 4.00 ± 0.13 | 11,380 |

**Synchronous per-event inserts cost about 23% throughput.** Batching is a
Phase 10 target.

### Fault injection (real process deaths)

| Scenario | Runs | Completed | Recovered runs | Duplicate side effects | Notes |
|---|---|---|---|---|---|
| SIGKILL 1 of 4 workers at t = 2 s (current engine, ticket workflow) | 3 × 40 | **120/120** | 1 per repetition | **0** (40 tickets per repetition) | Recovery 5.7 / 6.4 / 6.6 s after the kill (lease TTL 5 s + reclaim 1 s); 1 in-flight step re-executed per repetition |
| SIGKILL 1 of 4 workers at t = 2 s (pre-upgrade engine) | 3 × 40 | **117/120** | 0 | n/a | One run per repetition stuck in `running` until the 45 s timeout: the BLPOP job died with the worker |
| `os._exit(137)` right after a step returned, before its checkpoint (`STAGEHAND_FAULTS=after_node_execute:exit@5`) | 3 × 40 | 120/120 | 1 per repetition | **0** | The crashed step re-ran; receipts prevented duplicate tickets |
| Every job delivered 3× (90 messages per 30 runs) | 3 × 30 | 90/90 | 0 | **0** | No step re-executed; duplicates acknowledged |
| Mock provider: 10% transient errors + 5% HTTP 429 | 3 × 40 | 120/120 | 0 | — | 14–21 retries per repetition |

**Container pauses** (`docker pause` for 3 s, from the first full run; that
run's raw JSON was lost, and these numbers come from its console log):

- Redis pause: 30/30 and 30/30 completed.
- Postgres pause, repetition 1: 30/30 completed.
- Postgres pause, repetition 2: interrupted. During it, the container VM
  (Colima) restarted and stopped every container on the machine.

The harness now writes results after every scenario, and these scenarios are
opt-in (`--include-container-pauses`).

### Admission control under concurrency (real API process)

Setup: capacity 20, 80 requests from 40 concurrent clients, no consumers.

- **20 admitted, 60 refused with 429, 0 over-admitted.**
- Every 429 carried a `Retry-After` header and `retry_after_seconds` in the
  body.
- Median latency: 227 ms admitted, 113 ms refused.
- This ran while a local-model inference job was using the machine, so treat
  the latency figures as indicative only.

### Not measured / limitations

- **Single machine.** Everything ran on one laptop: Postgres and Redis share it
  with the workers. These are not production-capacity numbers, and no claim of
  linear scaling beyond 8 workers is made.
- **Mock latency only.** Real providers add network variance and rate limits.
  Local Ollama serializes generation on one GPU (see Phase 6).
- **Stalled heartbeats.** Lease expiry under a stalled heartbeat is covered by
  integration tests (`test_durable.py`), not by this benchmark.

---

## Local-model routing evaluation (real inference)

Results are filled in by Phase 6 (`apps/worker/evals`). See [evals.md](evals.md).

---

## Adaptive Model-Routing Benchmark (Milestone 15)

> **SIMULATED.** Quality and latency come from fixed distributions; no model is
> called. Superseded for decision-making by the real-inference evaluation
> above. Kept unchanged for history.

Compares two policies over a mixed workload of easy and hard tasks:

- **Baseline** — always use the strong model (gpt-4o).
- **Adaptive** — the UCB1 router picks cheap (gpt-4o-mini) vs. strong per task,
  learning from a blended reward.

### How to reproduce

```bash
cd apps/worker
.venv/bin/python benchmarks/routing_benchmark.py
```

Deterministic (`SEED = 7`), 2,000 runs, exploration weight `c = 1.0`.

### Results (2,000 runs)

| Metric              | Baseline (strong) | Adaptive (UCB) | Change      |
| ------------------- | ----------------- | -------------- | ----------- |
| Avg cost / run      | $0.0775           | $0.0385        | **−50.3%**  |
| Avg quality (0–1)   | 0.942             | 0.910          | −3.3%       |
| Avg latency (ms)    | 7,125             | 5,105          | **−28.4%**  |
| Routing mix         | 100% strong       | 52% cheap / 48% strong | — |

The router converges to the correct model per task type:

| Task type          | Difficulty | Learned choice | Share to that model |
| ------------------ | ---------- | -------------- | ------------------- |
| summarize          | easy       | gpt-4o-mini    | 73%                 |
| classify           | easy       | gpt-4o-mini    | 70%                 |
| extract            | easy       | gpt-4o-mini    | 68%                 |
| multi_step_reason  | hard       | gpt-4o         | 79%                 |
| synthesis          | hard       | gpt-4o         | 74%                 |

**Stability check.** Cost reduction is *stable and improves* with volume
(50.0% → 55.4% from 500 → 50,000 runs) while the quality gap *shrinks*
(−4.4% → −1.2%). This confirms the savings come from genuine exploitation of the
cost/quality frontier, not from early exploration noise.

### What is real vs. modeled

**Real (imported directly from the application, not reimplemented):**

- `select_model` — the exact UCB1 selection policy the worker uses at runtime
  (`worker/ai/ucb_router.py`).
- The reward function `0.7·quality + 0.2·latency + 0.1·cost`, identical to
  `app/services/routing_service.compute_reward`.
- Per-1K-token prices for gpt-4o-mini and gpt-4o
  (`worker/ai/providers/openai_provider.py`) — real published OpenAI rates
  (~29× cost difference per run).

**Modeled (a simulation — no real LLM is called):**

- Per-task *quality* and *latency* outcomes are drawn from fixed, documented
  distributions (see `BEHAVIOR` in the benchmark). The cheap model is modeled at
  near-parity on easy tasks (classify/extract/summarize) and clearly weaker on
  hard tasks (multi-step reasoning/synthesis); the strong model is uniformly high
  quality but slower and ~29× more expensive per run.
- Per-run token usage reflects a **multi-agent run** (several chained model
  calls: ~8k input / 2.5k output tokens total), consistent with Stagehand's
  multi-node workflows.

The benchmark measures **what the router does** given realistic cost/quality
trade-offs; it is not a claim about a specific LLM's measured quality. Swapping
the modeled outcomes for a live provider (set `OPENAI_API_KEY`) and real eval
scores would turn this into a live benchmark with no code changes to the router.

### Engineering note

An earlier run with single-call token sizes (~500/150) showed cost reduction
*decaying* with volume (36% → 20%). Root cause: `cost_score = min(1, $0.05/cost)`
**saturates to 1.0 for any run under $0.05**, so for tiny runs the reward's cost
term carries no signal and the router cannot distinguish the cheap model. Real
multi-agent runs cost more than $0.05, which restores the cost signal and yields
stable savings. A future improvement is to normalize `cost_score` against the
candidate set rather than a fixed cap, so routing stays cost-aware at any run
size.
