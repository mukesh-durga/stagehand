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

## Routing reward and policies

**Phase 18 rewrote this part. See [routing.md](routing.md).** In short:

- The reward is computed **per routed step**, from that step's latency and
  tokens (or cost), with fixed normalization constants. It is no longer based
  on whole-run latency or cost relative to the run's budget (audit A-EV-5).
  Worker and API implementations share `infra/reward_vectors.json`.
- Feedback goes to the model that was routed. A failed call is reward 0 at
  once, even if a fallback answered (A-EV-6). An unavailable model gets no
  reward, and the router skips it for a cooldown.
- Rewards live in the idempotent `routing_decisions` log, so repeated or
  concurrent evals cannot double-count (A-EV-7).
- Policies: `ucb1` (default, exploration 0.5; was 1.0), `sliding_window_ucb`,
  `discounted_ucb`, `rule`, `always_cheap`, `always_strong`. Each keeps its
  own statistics.

**Still true from before:**

- Quality is the mean of reference-based evaluators; the judge is used only
  if none ran.
- Latency or cost evals alone never update the router.
- Missing feedback is never treated as a neutral reward.

**Measured property of UCB1 vs discounting**, from `tests/test_evals.py`.
These tests now drive the production policy classes, at c = 1:

- UCB1's time to react to a model breaking grows with how long the system was
  stable: about 167 steps after 300 stable steps, about 3,134 after 10,000.
- Discounted UCB with γ = 0.99 reacts in about 130 steps regardless of history.
- γ = 0.95 over-explores and never settles.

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
