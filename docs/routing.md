# Adaptive Model Routing (Phase 18)

An agent step with `modelPolicy: "adaptive"` picks a model, the "cheap" or
the "strong" one, at run time. This page covers:

- the policy interface;
- how decisions and rewards are recorded;
- how the router handles cold starts, delays, failures and shifting workloads;
- the three kinds of evidence: **simulated**, **offline replay** and **online**.

The router *node*, which handles control flow, is a different thing:
[router.md](router.md).

## Policies

Configure them per step with `routingPolicy`. The API validates the config
when the workflow is saved, and the worker validates it again at run time.

| `type` | Learns | Parameters | Use when |
|---|---|---|---|
| `ucb1` (default; `ROUTING_POLICY`) | yes | `exploration` (c, default `UCB_EXPLORATION_WEIGHT` = **0.5**) | the workload is roughly stable |
| `sliding_window_ucb` | yes | `exploration`, `window` (observations, default 50) | the workload or the models are expected to shift |
| `discounted_ucb` | yes | `exploration`, `gamma` (default 0.95) | as above; it lost to the sliding window in every comparison here |
| `rule` | no | `rules: [{when: <condition>, model}]`, `default` | a known input feature decides (router-node condition language, evaluated on the step input) |
| `always_cheap` / `always_strong` | no | none | baselines; pinning |

```json
{"modelPolicy": "adaptive",
 "routingPolicy": {"type": "sliding_window_ucb", "window": 50, "exploration": 0.5}}
```

**Implementation:**

- Policies: `apps/worker/worker/ai/routing/policies.py`.
- Decision log and statistics: `store.py`.
- Reward: `reward.py`.
- Facade used by the agent node: `__init__.py`.
- No other algorithms were added. The spec asked for these five, and nothing
  measured here justified more.

## Decisions and rewards

Every adaptive decision is a row in `routing_decisions` (migration 0017),
keyed by `(run_id, node_id)`:

```
decide    worker, before the call      outcome=pending, reward NULL
finish    worker, after the step       completed | failed | unavailable | aborted
                                       failed -> reward 0 at once
evaluate  API, POST /runs/{id}/eval    completed rows get quality and reward
```

A policy's statistics come from the rows that have a reward, for **its own**
`(route_key, policy)`. The route key is `workflow:version:node`.

**Delayed rewards.**
- Quality arrives when the run is evaluated, which may be much later or never.
- A decision still waiting for its reward is *pending*. Pending decisions add
  to the model's count in the exploration bonus, but not to its mean. Before
  the first reward arrives, the mean is optimistic (1.0).
- So a burst of concurrent runs does not send every request to the same model
  while its feedback is outstanding (simulated: the first 16 decisions split
  50/50 instead of 100% cheap).
- After `ROUTING_PENDING_TTL_S` (900 s) an unevaluated decision stops counting
  as pending. Missing feedback is never treated as a reward.

**Cold start.** A model with no observations and nothing pending is tried
first, in candidate order (cheap before strong).

**Failed inference.**
- The routed model's call failed (after its retries): reward 0, recorded
  immediately. This is also the case when a fallback model then answered.
- The fallback's answer is **not** credited to the routed model (audit
  A-EV-6), and a later eval of the run does not change that.

**Model availability.**
- "Model not found" (404) or an exhausted rate limit is recorded as
  `unavailable`. That is **not** a reward: an outage says nothing about answer
  quality.
- The model is skipped for `ROUTING_UNAVAILABLE_COOLDOWN_S` (60 s), based on
  its latest finished outcome on **any** route. A later success clears it.
- If every model is unavailable, all are tried again.

**Aborted steps** (cancellation, lost lease, budget refusal) get no reward:
the model was not at fault.

**Recovery.** A step that runs again after a crash reuses its recorded
decision instead of drawing again. It shows `recovered: reusing the recorded
decision` in the trace.

**Idempotent feedback** (audit A-EV-7).
- An eval only fills rows `WHERE reward IS NULL`, and each decision is one
  row. Repeated or concurrent evals cannot count twice, and there is no
  read-modify-write counter to lose an update.
- The old `model_routing_stats` table is no longer written. Its historical
  rows remain, and `POST /routing/stats/reset` clears both.

**Trace.**
- `routing_decision` carries the policy, its parameters, per-model `n`,
  `mean`, `pending` and `unavailable`, the UCB scores, and the reason.
- The reason says `explore` or `exploit`: whether the pick differed from the
  greedy (highest-mean) model.

## Reward (one definition everywhere; audit A-EV-5)

```
quality  in [0, 1]        reference-based eval score of the run (judge only if none ran)
latency  = 1 - min(1, step_latency_ms / REWARD_LATENCY_REF_MS)      8000
resource = 1 - min(1, step_cost_usd / REWARD_COST_REF_USD)           0.01  (priced models)
           1 - min(1, step_tokens / REWARD_TOKEN_REF)                1000  (local models)
reward   = 0.7 * quality + 0.2 * latency + 0.1 * resource           failed call: 0
```

- **Per step, not per run.** Latency and tokens are those of the routed step
  itself (its wall time, including retries). A fast step in a slow run is no
  longer penalised for the rest of the run.
- **Fixed references.** The run's budget is no longer used, so the same step
  earns the same reward whatever budget its run had.
- **One formula.**
  - The worker (`reward.py`) and the API (`routing_service.step_reward`) each
    implement it. Both are tested against `infra/reward_vectors.json`.
  - The offline replay and the online experiment call the worker
    implementation.
- **Shared quality.** Quality is still a **run-level** score, shared by every
  routed step of the run. Per-step quality would need step-level reference
  answers, which the eval API does not have.

## Evidence

The three kinds of evidence are kept apart:

| Kind | What runs | Files |
|---|---|---|
| **Simulated** | production policies + statistics + reward; outcomes drawn from known distributions (no model calls) | `evals/routing_sim.py` → `evals/results/routing_sim.json` |
| **Offline replay** | production policies over **logged** real outcomes (each of 202 tasks run once on both models) | `evals/routing_experiment.py` → `routing_experiment.json` |
| **Online** | real agent steps on local Ollama; the production policy reads `routing_decisions` in Postgres; quality is scored and written back before the next step | `evals/online_routing.py` → `online_routing.json` + `online_routing_rows.jsonl` |

`tests/test_routing_policies.py::test_sql_statistics_match_the_shared_aggregation`
checks that the SQL store and the in-memory aggregation the simulator uses
produce the same statistics.

### Simulated (50 seeds × 400 steps; "matched": 200 seeds × 60 steps)

The reward uses fixed latencies and tokens per model:
- cheap: 300 ms, 150 tokens;
- strong: 1500 ms, 180 tokens.

Quality is Bernoulli. Regret is against the per-step best **expected**
reward. "±" is a 95% interval over seeds (normal approximation). Adaptation is
measured in steps after the change, until 80% of a rolling window of 20 picks
go to the new best model.

| Scenario | Best learning policy (regret) | UCB1 c=0.5 | UCB1 c=1 (old default) | Notes |
|---|---|---|---|---|
| stationary (strong better) | UCB1 c=0.5: 4.8 ± 1.0 | 4.8 ± 1.0 | 11.4 ± 0.8 | sliding W=200 c=0.5: 7.4 ± 0.9 |
| shift at T/2 (cheap best → strong best) | sliding W=200 c=0.5: 8.1 ± 0.5 (adapt 24 ± 2) | 10.9 ± 0.8 (adapt 25 ± 2) | 14.1 ± 0.6 | rule on the task feature: 0 |
| late shift (1000 steps, change at 700) | sliding W=200 c=0.5: 16.3 ± 0.6 (adapt 26 ± 3) | 22.7 ± 1.5 (adapt 33 ± 6) | 26.6 ± 0.9 | always strong: 23.1 |
| drift (cheap decays) | sliding W=200 c=0.5: 7.7 ± 0.9 | 9.5 ± 1.0 | 12.5 ± 0.7 | |
| outage (strong down 20% of the run) | UCB1 c=0.5: 8.7 ± 0.6 | 8.7 ± 0.6 | 11.6 ± 0.4 | always strong: 55.1 (79 failed calls); learners ≈ 8 failed calls, about one per cooldown |
| rewards delayed 20 steps | UCB1 c=0.5: 5.3 ± 0.7 | 5.3 ± 0.7 | 10.8 ± 0.9 | without pending-awareness: 6.6 ± 0.8 (UCB1 c=0.5); discounted γ=.99 c=0.5 10.8 with vs 14.6 without |
| cold burst (16 decisions before any reward) | UCB1 c=0.5: 5.0 ± 0.8 | 5.0 ± 0.8 | 10.6 ± 0.8 | burst split 50/50 with pending-awareness, 0/100 without |
| matched (online workload, 60 steps) | sliding W=20/30 c=0.5: 2.5 ± 0.1 | 3.2 ± 0.2 | 3.5 ± 0.1 | differences ≈ 0.01 reward per step |

**What the simulation shows:**

1. **c = 0.5 beats c = 1 in every scenario, for every policy family.** The
   reward gaps between models are about 0.1–0.2. Against those, c = 1 keeps
   exploring the worse model too long. *Default changed to 0.5* (also
   supported by the replay below).
2. **Forgetting pays only when the world changes.**
   - The sliding window (W = 200, c = 0.5) cut regret after a late shift by
     28% (16.3 vs 22.7) and adapted faster (26 vs 33 steps).
   - It cost about 2.7 regret per 400 steps (+56%) when nothing changed.
   - Discounted UCB lost to the sliding window at comparable memory in every
     scenario.
   - UCB1 stays the default. The sliding window is the documented choice for
     shifting workloads.
3. **Pending-awareness helps with delayed rewards.** It reduced regret in
   every learning configuration with 20-step delays, by 11–29%.
4. **A correct rule beats learning, when one exists.** The rule policy had
   zero regret because its feature identified the phase exactly. Learning is
   for when no such feature is known.

### Offline replay (logged real outcomes; held-out n = 82; 30 task orderings)

| Policy | Frozen greedy quality | **Live (production) quality** | Live latency | Live strong share | Live reward (95% over orderings) |
|---|---|---|---|---|---|
| always strong | 0.782 | 0.782 | 756 ms | 100% | 0.817 |
| always cheap | 0.548 | 0.548 | 115 ms | 0% | 0.671 |
| rule (table fixed before results) | 0.731 | 0.731 | 655 ms | 45% | 0.783 |
| UCB1 c=1 (old default), per category | 0.753 | **0.725** | 527 ms | 63% | 0.783 ± 0.006 |
| **UCB1 c=0.5**, per category | 0.742 | **0.743** | 562 ms | 70% | **0.794 ± 0.004** |
| sliding W=50 c=0.5, per category | 0.742 | 0.744 | 562 ms | 70% | 0.795 ± 0.005 |
| discounted γ=0.99 c=0.5, per category | 0.745 | 0.729 | 545 ms | 67% | 0.786 ± 0.005 |
| UCB1 c=0.5, one route key | 0.782 | 0.761 | 712 ms | 92% | 0.803 ± 0.004 |

**Correcting the earlier headline (audit A-EV-1).**
- The pre-Phase-18 headline, "96.3% of strong quality at −20.5% latency",
  was the **frozen greedy** reading (0.753 / 0.782, 601 vs 756 ms). This
  replay reproduces it exactly, which confirms the port.
- The **production** behaviour, which keeps exploring, is lower: **92.6% of
  strong quality at −30% latency** with c = 1, and **95.0% at −26%** with
  c = 0.5.
- Per-category route keys are what make the savings possible. With a single
  key, UCB1 converges towards always-strong.
- The "±" intervals cover task *orderings* only. Task sampling and model
  noise are not covered (audit A-EV-3; Phase 19).

### How parameters were chosen (and what could leak)

- **Default exploration c = 0.5.** It was chosen from the simulation, which
  uses no task data. On the replay's **explore (tuning) split** alone, c = 0.5
  had regret 9.7 against 10.8 for c = 1 (SD ≈ 1.7 over 30 orderings). The
  held-out numbers above only confirm that choice; they were not used to pick
  it.
- **Online parameters.** They were fixed from the "matched" simulation before
  the online run. That simulation is calibrated with per-category mean
  quality and median latency computed over **all 202** logged tasks, both
  splits. This is a mild leak of held-out statistics into the choice of
  window and γ for the online run. Phase 19 adds separate tuning, development,
  held-out and adversarial splits to close it.

### Online (real inference; `evals/online_routing.py`)

**Setup.**
- Models: qwen2.5:0.5b (cheap) and qwen2.5:3b (strong) on local Ollama,
  measured with no other client on the server.
- Workload: 80 agent steps, a shift from 40 "easy" tasks (extraction,
  JSON generation, summarization) to 40 "hard" ones (tool calling,
  reasoning).
- Every learning policy ran 3 seeds, each a different task order. The
  baselines ran once, because their choices don't depend on order.
- 1,200 real model calls, all completed (no failed or unavailable calls).
- "Range" is the min–max over the 3 seeds; 3 seeds is too few for an
  interval.
- Regret is per task, against the better of the two baseline runs on that
  task (temperature 0; latency varies a little run to run).

| Policy | Reward (range) | Quality | Success | Mean latency | p95 latency | Strong share easy / hard | Regret (range) | Steps to adapt | Exploratory picks |
|---|---|---|---|---|---|---|---|---|---|
| always cheap | 0.669 | 0.549 | 0.53 | 165 ms | 243 ms | 0 / 0 | 16.2 | never | 0 |
| always strong | **0.844** | **0.842** | 0.80 | 1,195 ms | 3,744 ms | 1 / 1 | 2.1 | — | 0 |
| rule (table fixed before results) | **0.844** | 0.837 | 0.81 | 1,061 ms | 3,389 ms | 0.45 / 1 | 2.1 | — | 0 |
| UCB1 c=0.5 (new default) | 0.795 (0.772–0.815) | 0.756 | 0.72 | 790 ms | 2,654 ms | 0.42 / 0.75 | 6.0 (4.4–7.9) | 14.3 | 27.7 / 80 |
| UCB1 c=1 (old default) | 0.810 (0.790–0.836) | 0.778 | 0.74 | 1,226 ms | 2,718 ms | 0.51 / 0.73 | 4.8 (2.8–6.5) | 14.3 | 26.3 / 80 |
| **sliding window W=20 c=0.5** | **0.826** (0.807–0.845) | 0.802 | 0.77 | 844 ms | 2,702 ms | 0.42 / 0.85 | **3.5** (2.0–5.1) | **12.3** | 20.7 / 80 |
| discounted γ=0.95 c=0.5 | 0.808 (0.783–0.822) | 0.778 | 0.74 | 873 ms | 2,821 ms | 0.48 / 0.78 | 5.0 (3.9–7.0) | 14.0 | 23.7 / 80 |

- "Steps to adapt": steps after the shift until 8 of the last 10 picks went
  to the strong model.
- "Exploratory picks": the reason says "explore" or "untried".
- Total tokens were similar for every policy: 11,100–12,200 per 80 steps,
  except always-cheap (9,400).
- Engine plus routing overhead was a median of about 7 ms per step. That
  covers the statistics query, the decision insert and graph orchestration.
- Wall time for the 80 steps: always-strong 96 s, sliding window 68 s,
  UCB1 c=0.5 64 s.

**What the online run shows (and does not):**

1. **At this horizon, learning did not beat a good fixed choice.**
   - Always-strong and the correct rule table both earned 0.844; the best
     learner earned 0.826.
   - On the easy tasks, the strong model is nearly as good *and* only about
     0.5 s slower. Against the 8 s latency reference that is a reward gap of
     about 0.01, so exploration there cost reward without much to gain.
   - With 80 steps, the exploration cost is never paid back. That is what the
     matched simulation predicted (always-strong regret 0.6 vs 2.5–3.5 for
     learners).
2. **What learning buys here is latency.** The c = 0.5 learners cut mean
   latency by 27–34% against always-strong (790–873 ms vs 1,195 ms), at
   0.04–0.09 lower quality. UCB1 with c = 1 was not faster (1,226 ms).
   (Corrected in Phase 34: this sentence said 29–34% for all learners.) Whether that trade is worth it depends on the weights. The default
   weights (0.7 quality / 0.2 latency) say no for this workload.
3. **Sliding window was the best learner,** as the matched simulation
   predicted (pre-registered parameters):
   - highest reward of the learners in all 3 seeds;
   - lowest regret;
   - fastest adaptation after the shift (12.3 steps);
   - fewest exploratory picks.
4. **c = 0.5 vs c = 1 is not resolved online.** c = 0.5 came out slightly
   *lower* (0.795 vs 0.810), but the seed ranges overlap. The matched
   simulation puts the expected difference at about 0.007 reward per step;
   3 seeds cannot resolve that. The default stays 0.5, on the 50-seed
   simulation and the 30-ordering replay. The online result is reported as
   it came out.
5. **Every decision was made, executed and learned from through production
   code.** That means `routing_decisions` in Postgres, the agent node, the
   real model, the reference scorer, and the next decision reading the
   update.

**Limits.**
- Two models; 80 tasks per run; 3 seeds; one machine.
- The task categories make the shift abrupt.
- Quality is a reference score on synthetic tasks.
- None of these results show cost savings on paid APIs: all inference was
  local, at $0.

**Recommendation.**
- If a reliable feature tells the tasks apart, use a `rule` policy.
- If the workload is unknown or shifts, use `sliding_window_ucb`.
- Adaptive routing pays only on long-lived routes where the cheap model is
  clearly good for a sizeable share of traffic.
