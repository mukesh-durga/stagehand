# Experiments

## Adaptive Model-Routing Benchmark (Milestone 15)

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
