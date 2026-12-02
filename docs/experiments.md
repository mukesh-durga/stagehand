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

Method: [evals.md](evals.md). **All numbers below come from real local
inference** with Ollama 0.40.18 on the same M3 Pro. Models, all Q4_K_M
quantization, default Ollama settings, `num_parallel=1`:

| Role | Model | Parameters |
|---|---|---|
| cheap | `qwen2.5:0.5b` | 0.49B |
| strong | `qwen2.5:3b` | 3.1B |
| judge | `llama3.2:3b` | 3.2B (a different model family, to avoid self-preference) |

Every task ran once per model at temperature 0, seed 7, after a warm-up call.

- Latency is wall-clock per task, single request at a time on a Metal GPU.
- Financial cost is **$0** (local compute). The resource term of the reward
  therefore uses tokens.

**Reproduce** (from `apps/worker`):

```bash
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:3b && ollama pull llama3.2:3b
.venv/bin/python -m evals.run_models --models qwen2.5:0.5b qwen2.5:3b       # ~10 min
.venv/bin/python -m evals.routing_experiment --cheap qwen2.5:0.5b --strong qwen2.5:3b --seeds 30
.venv/bin/python -m evals.online_validation --cheap qwen2.5:0.5b --strong qwen2.5:3b --per-category 15
(cd ../api && JUDGE_MODEL=llama3.2:3b .venv/bin/python benchmarks/judge_consistency.py)
```

**Raw data** (`apps/worker/evals/results/`):

- `outcomes-*.jsonl`: every output, score, latency and token count;
- `routing_experiment.json`, `online_validation.json`, `judge_consistency.json`.

### Model capability (all 202 tasks)

| Category | n | 0.5B quality | 0.5B latency | 3B quality | 3B latency |
|---|---|---|---|---|---|
| classification | 54 | 0.59 | 29 ms | 0.74 | 73 ms |
| extraction | 30 | 0.91 | 213 ms | 0.91 | 714 ms |
| JSON generation | 20 | 0.99 | 240 ms | 1.00 | 694 ms |
| multi-step workflow (real engine) | 12 | 0.00 | 170 ms | 0.42 | 483 ms |
| reasoning | 30 | 0.27 | 68 ms | 0.57 | 2,513 ms |
| summarization | 12 | 0.94 | 225 ms | 0.87 | 681 ms |
| tool calling (executed) | 20 | 0.00 | 165 ms | 1.00 | 738 ms |
| tool selection | 24 | 0.83 | 39 ms | 1.00 | 159 ms |
| **all** | 202 | **0.586** | **118 ms** | **0.811** | **729 ms** |

The two models are genuinely different:

- The 0.5B model fails tool calling. It writes `116 + 41 * 8` where the task
  needs `(116 + 41) * 8`.
- It fails multi-step workflows, emitting malformed JSON such as a stray `}`
  inside the expression.
- On reasoning it answers immediately without working.
- It **matches or beats** the 3B model on extraction, JSON generation and
  summarization, at about a third of the latency.

### Routing policies (held-out tasks, n = 82, policies trained on 120 explore tasks; mean of 30 task orderings)

> **Phase 18 update ([routing.md](routing.md)).** The replay now drives the
> production policy classes and reward. It reports the **live** production
> behaviour (keeps exploring) next to the frozen greedy reading below. Live
> UCB1 gives 92.6% of strong quality at −30% latency with c = 1, and 95.0% at
> −26% with c = 0.5 (the new default). The table below is the pre-Phase-18
> frozen reading, kept for history; the replay reproduces it exactly. The same
> page has the simulated and **online** (real inference) policy comparisons.

> **Audit corrections (Phase 14, [IMPLEMENTATION_AUDIT.md](audit/IMPLEMENTATION_AUDIT.md)).**
> (1) The split is 82 held-out / 120 explore (earlier text said 80/122; the
> results file always said 82). (2) On held-out tasks the UCB1 row is a
> **frozen greedy** policy (`exploit()`), not the production `select_model`,
> which keeps its exploration bonus and keeps learning. (3) "±" values are the
> standard deviation across 30 task *orderings*, not confidence intervals; each
> task was run once per model at temperature 0 on one machine, so model and
> latency noise are not sampled. (4) The "rule table fixed before results" was
> committed together with the results and cannot be independently verified.
> Phase 18 adds online experiments with the production policy and task-level
> bootstrap intervals.

| Policy | Quality | Success (≥ 0.75) | Mean latency | Tokens | Strong share |
|---|---|---|---|---|---|
| always cheap (0.5B) | 0.548 | 0.524 | 115 ms | 101 | 0% |
| always strong (3B) | **0.782** | 0.756 | 756 ms | 120 | 100% |
| rule-based (table fixed before results) | 0.731 | 0.707 | 655 ms | 120 | 45% |
| **UCB1** (per-category route key) | **0.753 ± 0.026** | 0.730 | **601 ± 123 ms** | 118 | 69% |
| discounted UCB (γ = 0.99) | 0.753 | 0.729 | 600 ms | 118 | 69% |
| UCB1, single global route key | 0.782 | 0.756 | 756 ms | 120 | 100% |
| hindsight oracle (reference only) | 0.826 | — | — | — | — |

**Reading the results:**

- **UCB1 vs always-strong.** UCB1 kept **96.3% of the strong model's
  held-out quality** (0.753 vs 0.782) at **20.5% lower mean latency** (601 vs
  756 ms). The p95 latency fell only slightly (2,719 vs 2,938 ms), because it
  is dominated by reasoning tasks, which correctly go to the strong model.
  Token use is about the same.
- **Exploration cost.** On the 120 explore tasks, UCB1's cumulative reward
  regret against the oracle was 10.8 ± 1.8, with the strong model chosen 58%
  of the time.
- **UCB1 vs the rule table.** UCB1 beat the rule table because the rules were
  wrong about classification. The table, written beforehand, sent
  classification to the cheap model; the data showed it needs the strong one
  (UCB1 routed 93% of classification to 3B). UCB1 also learned to send JSON
  generation and summarization entirely to 0.5B, where it is as good or
  better.
- **Route-key granularity matters.** With one global key, UCB1 converges to
  always-strong: the strong model is better on average, so no savings remain.
- **The oracle bound.** The oracle (0.826) is *above* always-strong, because
  the cheap model wins on some individual tasks. Routing per category recovers
  part of that.
- **Note on "quality retained".** This is a relative ratio of mean scores on
  80 tasks. It is not an absolute guarantee, and categories differ widely (see
  the per-category table in `routing_experiment.json`).

### Feedback robustness (UCB1, held-out)

| Feedback | Quality | Strong share | Mean latency |
|---|---|---|---|
| immediate, complete | 0.754 | 69% | 601 ms |
| delayed 10 tasks | 0.743 | 65% | 503 ms |
| delayed 40 tasks | 0.732 | 63% | 505 ms |
| 30% of evaluations missing | 0.740 | 62% | 500 ms |
| 60% of evaluations missing | 0.719 | 52% | 426 ms |

Missing or late feedback degrades quality gradually: with 60% of evaluations
missing, quality falls by 0.035. Because missing feedback never updates the
router, it leaves more decisions at the cold-start default (the cheap model).

### Non-stationary workloads (synthetic perturbations of the real logs)

606-step streams; the change happens at the midpoint; metrics are taken after
an adaptation window.

| Change | Policy | Strong share after change | Mean reward after change |
|---|---|---|---|
| cheap-model latency ×6 | UCB1 | 69.8% | 0.809 |
| cheap-model latency ×6 | discounted UCB (γ = 0.99) | 65.6% | 0.806 |
| cheap-model outage (quality 0) | UCB1 | 89.4% | 0.782 |
| cheap-model outage (quality 0) | discounted UCB (γ = 0.99) | 86.8% | 0.768 |

**Discounted UCB did not beat UCB1 here.** With about 75 decisions per category
before the change, UCB1's counts are still small enough to adapt. The
advantage of discounting appears only after long stable histories:

- in synthetic tests, UCB1 takes about 3,100 steps to switch after 10,000
  stable steps, while discounted UCB takes about 130 (`tests/test_evals.py`);
- the price is extra exploration while nothing changes.

Production keeps UCB1. Discounted UCB is documented as the option for
long-lived routes.

### Online validation of the production loop (real processes)

Setup: real API and worker processes, `MODEL_PROVIDER=ollama`, an adaptive
agent node. Each run went through the full loop:

1. the agent node's UCB reads `model_routing_stats` and picks a model;
2. the run executes with real inference;
3. `POST /runs/{id}/eval` scores it against the reference;
4. `routing_service` updates the stats for the next run.

Results: **30/30 runs completed**, and every decision was recorded as a
`routing_decision` trace event.

| Workflow | Runs | Quality | Strong share, 2nd half |
|---|---|---|---|
| classification | 15 | 0.533 | 62.5% |
| tool selection | 15 | 0.933 | 62.5% |

**A bug this caught.** The first online pass scored tool selection at 0.067
against 1.0 offline. Cause: the API `classification` evaluator normalized the
model output (`mock_create_ticket` → `mock create ticket`) but not the label
set, so labels with underscores could never match. The evaluator was fixed
and a regression test added (`test_classification_matches_underscored_labels`).

Fifteen runs per route is still mostly exploration. This validates that the
integrated loop works; it is not a policy-quality measurement.

### LLM-judge consistency (24 real summaries, judge `llama3.2:3b`)

- **Agreement:** the greedy and temperature-0.7 samples agreed exactly on
  **24/24** items.
- **Correlation with the reference metric** (keyword coverage × length
  limit): **Pearson 0.14**, weak.
- **Means by model:**

  | Model | Judge mean | Reference mean |
  |---|---|---|
  | 0.5B | 0.958 | 0.938 |
  | 3B | 0.833 | 0.868 |

  Both rank 0.5B above 3B.

The judge is therefore stable but only weakly aligned with the reference
metric on this small set. Stagehand uses reference-based evaluators first and
the judge only when no reference exists.

**Follow-up (Phase 19, [eval-suite.md](eval-suite.md#why-the-judge-correlated-014-with-the-reference-appsapibenchmarksjudge_investigationpy)).**
- The 0.14 is a range-restriction effect: almost every natural summary sat at
  the ceiling of both scores.
- On constructed summaries with a known quality order, the judges correlate
  0.59 (llama 3B) and 0.62 (qwen 3B) with the reference, and rank the
  correct summary above each degraded one (AUC 0.71–1.00).
- They catch changed numbers better than the keyword reference does (AUC
  0.85–0.90 vs 0.76), and partial coverage worse.
- The two samples never disagreed (0 of 192), so the consistency check is
  uninformative here.

### Limitations

- **Small dataset.** 202 synthetic tasks, 80 held out. Per-category held-out
  counts are 5–22, so category-level numbers are noisy.
- **Offline replay.** Routing ran over logged outcomes (full information).
  Real routing would see only the chosen model's outcome. The online check is
  small.
- **One machine, one generation at a time.** Under concurrent load, latencies
  would rise and the latency term would shift routing.
- **No API-cost claim.** Models are local, so no dollar savings are claimed.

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
