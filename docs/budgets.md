# Run Budgets and Resource Governance

Every workflow run has independent limits, resolved when the run is created and
stored on `workflow_runs.run_config_json`:

| Limit | Default | Enforced by |
|---|---|---|
| `max_steps` | 25 | orchestrator, before each step |
| `max_runtime_seconds` | 120 | orchestrator, before each step; per-call timeouts |
| `max_cost_usd` | 0.50 | budget ledger, before every model call |
| `max_tokens` | unlimited | budget ledger, before every model call |

API bounds (`RunConfig`): cost 0–100 USD, steps 1–1000, runtime 1–3600 s,
tokens 1–10M. Out-of-range values are rejected with 422.

## Mechanism: reserve → call → reconcile

`worker/engine/budget.py` (`BudgetLedger`) and `worker/engine/metering.py`.

1. **Reserve** the worst case before the provider is called:
   `estimated_input_tokens + max_tokens` output, priced for that model.
   Input is estimated at ~3 characters/token plus 8 tokens per message, which
   over-estimates typical English (~4 chars/token).
2. **Call** the provider. `model_called` is emitted only after the reservation is
   admitted, so a refused call never appears as attempted.
3. **Reconcile**: replace the reservation with the provider-reported usage.

Every attempt reserves separately: primary attempts, each retry, and the fallback
call. A budget refusal is non-retryable and never triggers fallback.

The ledger is guarded by a lock, so concurrent branches of one run share one
budget and cannot jointly overspend (tested with 50 concurrent reservations).

## Outcome handling

| Outcome | Accounting |
|---|---|
| Success with usage | Charge actual usage; release the rest |
| Success, no usage metadata | Charge the full reservation (`estimated_conservative`) |
| Provider raised an error | Release (assumes no billing; true for connection errors, 4xx, 5xx) |
| Attempt timed out | Keep reserved. The abandoned call may still be billed; it settles when it returns |
| Run ends with calls in flight | Charge every outstanding reservation in full |

## Cost provenance

`budget_json.cost_sources` records where costs came from:

- `simulated` — mock provider prices; no money is spent.
- `price_table` — provider-reported tokens × static list price (an estimate of
  the bill; OpenAI does not return dollar amounts).
- `price_table_unknown_model` — unpriced paid model, charged at the highest known
  price so it can't slip under a budget.
- `local_compute` — local inference (Ollama): $0 API cost. Token and runtime
  limits still apply.
- `estimated_conservative` — usage unknown; worst case charged.

## Guarantees

**Enforced by the platform:**

- No model call starts unless its worst case fits in
  `limit − consumed − outstanding reservations`.
- Retries, fallbacks and concurrent branches all draw from the same ledger.
- Runs stop with `termination_reason = budget_exceeded` and emit a
  `budget_exceeded` trace event naming the refused step.
- A `budget_warning` event fires once when utilization crosses 80%.

**Depends on provider behavior (not guaranteed):**

- Actual spend can exceed the limit only if a provider reports more usage than
  the reservation assumed. That would require input tokens above the estimate,
  or output above `max_tokens`. Any such overrun is recorded as `overrun_usd`
  and exhausts the budget for later calls.
- Dollar figures for paid providers are estimates from published prices, not
  invoices.
- Whether a failed or timed-out request is billed is decided by the provider;
  Stagehand assumes errors are not billed and timeouts may be.

## Exposure

- `GET /runs/{id}` returns `run_config`, `budget` (limit, consumed, remaining,
  reserved, overrun, utilization, cost sources) and `termination_reason`. The
  worker updates `budget_json` after every completed step, so in-flight runs show
  live consumption.
- The run detail page shows a Budget panel with utilization bars, cost basis and
  the termination reason.

## Test evidence

`apps/worker/tests/test_budget.py` (23 tests) and
`apps/api/tests/test_run_budget.py` (8 tests). Observed in those tests:
across the run-level budget scenarios, persisted `consumed_usd` never exceeded
`limit_usd`, and the 50-thread reservation race admitted exactly 25 of 50
requests against a 25-request budget. These are controlled mock workloads, not a
claim about every provider.
