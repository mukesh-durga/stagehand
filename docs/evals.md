# Evaluation and Adaptive Model Routing

This document covers how Stagehand measures answer quality and how its routers
learn when a smaller local model is good enough. Measured results are in
[experiments.md](experiments.md). This file describes method and limits.

## Evaluators (API: `POST /runs/{id}/eval`)

| Type | Kind | Score |
|---|---|---|
| `exact_match` | reference | output JSON equals the expected value |
| `normalized_match` | reference | case, punctuation and whitespace-insensitive text equality |
| `classification` | reference | expected label found in output (allowed label set); `format_score` = bare label |
| `field_accuracy` | reference | per-field equality, numbers within 1e-4 relative; partial credit |
| `json_schema` | reference | JSON Schema validation of the output |
| `tool_usage` | reference | expected tools appear in the trace |
| `latency`, `cost` | resource | against limits; **never averaged into quality** |
| `llm_as_judge` | model | local Ollama judge, 1–5 rubric → (s−1)/4, sampled twice (greedy, then temperature 0.7), spread reported |

- **Defaults:** `latency` and `cost`. Supplying `expected_label`,
  `expected_fields`, `expected_output`, `expected_schema` or `expected_tools`
  adds the matching reference evaluator.
- **No fabricated scores:** `llm_as_judge` returns **409** unless `JUDGE_MODEL`
  is set, and **503** if the judge can't be reached.

### LLM-judge limitations

- Small local judges are noisy.
- They favor longer, more fluent answers.
- They may prefer outputs from their own model family.

For these reasons Stagehand:

- uses the judge only when no reference-based evaluator ran (see the reward
  below);
- records both samples and their spread;
- keeps the rubric in `apps/api/app/services/judge.py`.

## Routing reward (`apps/api/app/services/routing_service.py`)

All terms are normalized to [0, 1] before weighting:

```
quality  = mean of reference-based quality evaluators (judge only if none ran)
latency  = 1 - min(1, run_latency_ms / REWARD_LATENCY_REF_MS)        # 8000 ms
resource = 1 - min(1, cost / run budget)           if the run had a price
           1 - min(1, total_tokens / REWARD_TOKEN_REF)  for $0 local runs   # 1000
reward   = 0.7 * quality + 0.2 * latency + 0.1 * resource
```

**Fixes to the original reward:**

- **Mixed units.** When no quality evaluator ran, the old code averaged latency
  and cost scores into "quality".
- **Neutral default.** With no evals at all, quality defaulted to 0.5.
- **Saturating cost.** `cost_score = min(1, $0.05 / cost)` saturated at 1.0
  for any run under $0.05, so the cost term carried no signal for cheap runs.
  For local models the cost is always $0, so that term is replaced by a token
  (compute) term.

**Feedback semantics:**

- The router is updated **once per run**, when the run first receives a
  *quality* evaluation.
- Runs that are never evaluated, or only have latency/cost evals, **never
  update the router**. Missing feedback is not treated as a neutral reward.
- Feedback may arrive late; delayed evaluations still update the router when
  they arrive.

## Routing policies

- **Production (worker):** `worker/ai/ucb_router.py`. UCB1 over
  `[cheap, strong]` per route key (`workflow:version:node`). Untried arms are
  tried first (cheap before strong), then
  `avg_reward + c·sqrt(ln(N+1)/n)` with c = 1.0. Every decision emits a
  `routing_decision` trace event with the scores and the reason.
- **Experiment policies** (`apps/worker/evals/routing_experiment.py`):
  - always-cheap and always-strong;
  - rule-based (category table fixed **before** results were seen);
  - UCB1, using the production scoring function `compute_ucb_score`;
  - discounted UCB, γ = 0.99 (non-stationary variant);
  - a hindsight oracle, used only as the regret reference.

**Measured property of the two UCB variants**, from `tests/test_evals.py` on
synthetic outcomes:

- UCB1's time to react to a model breaking grows linearly with how long the
  system was stable: about 167 steps after 300 stable steps, about 3,134 after
  10,000. Its counts never decay.
- Discounted UCB with γ = 0.99 reacts in about 130 steps regardless of history.
- γ = 0.95 over-explores and never settles.
- The cost: discounted UCB keeps sampling the worse arm more often during
  stationary periods.

## Dataset (`apps/worker/evals/dataset.py`)

202 synthetic, deterministic tasks. Hand-written items contain no real people
or customers; generated items use seed 7.

| Category | Tasks | Scorer |
|---|---|---|
| classification (sentiment, ticket routing) | 54 | label |
| extraction (name/date/amount → JSON) | 30 | field accuracy |
| reasoning (1–3 step arithmetic) | 30 | numeric answer |
| tool selection (4-tool catalog) | 24 | label |
| tool calling (calculator arguments, **executed**) | 20 | executed result |
| JSON generation (strict schema) | 20 | schema + fields |
| summarization | 12 | keyword recall × length limit |
| multi-step workflow (agent → calculator tool, **real engine**) | 12 | final value |

Each category is split **60/40 into explore/held-out** (stable hash order).
Routers learn only on explore tasks; reported quality is held-out only.
Success = quality ≥ 0.75.

## Offline replay vs online validation

- **Offline replay** (`evals.run_models` → `evals.routing_experiment`):
  - every task runs once on **each** model with real inference (temperature 0,
    seed 7), recording quality, latency and tokens;
  - policies are then replayed over these full-information logs with 30 task
    orderings;
  - this is the statistically meaningful comparison.
- **Robustness tests on the same logs:**
  - delayed feedback (10 and 40 steps);
  - dropped feedback (30% and 60%);
  - a global (non-contextual) route key;
  - two non-stationary perturbations: cheap-model latency ×6, and cheap-model
    outage. These perturbations are synthetic by construction.
- **Online validation** (`evals.online_validation`): real API and worker
  processes, real Ollama calls and the real reward path:
  - an adaptive agent node picks a model from `model_routing_stats`;
  - `POST /eval` with the reference updates the stats;
  - the next run reads them.
  This validates the integrated loop. Its sample size is small.
