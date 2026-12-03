# Real local inference: what was run and what it showed

Recorded 2026-12-03 (00:10 UTC) on one Apple M3 Pro laptop, Ollama 0.40.18,
no paid provider. Raw results:
[evidence/real_inference.json](evidence/real_inference.json).

## The stack

`scripts/dev_stack.sh start` runs the API on port 8010, two workers and the
web app on 5173. Workers use `MODEL_PROVIDER=ollama`:

| Role | Model |
|---|---|
| cheap | `qwen2.5:0.5b` |
| strong | `qwen2.5:3b` |
| eval and LLM judge | `llama3.2:3b` |

`GET /models` reported exactly these, all installed.

## Scenarios

`apps/worker/demos/validate_real_inference.py` drives the real API and real
workers and checks what the API and the trace return. All 10 scenarios
passed.

| Scenario | What was checked | Observed |
|---|---|---|
| Basic generation, each model pinned by name | The trace names the model; token counts come from the provider; cost is $0 with `cost_source: local_compute` | `qwen2.5:0.5b`: 32→21 tokens, 152 ms<br>`qwen2.5:3b`: 32→19 tokens, 419 ms<br>`llama3.2:3b`: 44→36 tokens, 2.6 s |
| Dynamic tool calling | The model chose `calculator`; the tool's result is correct for what was asked; the answer uses it | Calculator called and its result used (but see the model error below) |
| Structured output and conditional routing | JSON output drives a router; the branch not taken is skipped | Positive and negative reviews each took the right branch |
| Parallel branches | Three model branches overlap in time | All three overlapped; the run took 676 ms |
| Adaptive routing (UCB) | A `routing_decision` is traced for each run; both models are explored | Alternated 0.5b / 3b over 6 runs |
| Agent iteration limit, token budget, runtime limit | The run stops with the right `termination_reason` | `agent_limit`, `budget_exceeded`, `max_runtime_exceeded` |
| Cancellation during a model call | Cancelled; the next node never starts | Cancelled in 0.7 s |
| Retry and fallback | A missing model falls back; a 1 ms timeout retries, then reports the failing node | `fallback_used` traced<br>`Node 'agent' failed: operation timed out after 1ms` |
| Replay, diff, evaluation | Replay is linked to the original; the diff compares nodes; the local judge scores | See the judge's verdict below |
| Reconciliation | An uncertain side effect waits for an operator; resolving it resumes the run without sending again | 1 notification receipt, resolved, run completed |

### The model error, and the judge that caught it

For the input `1234 * 5678`, `qwen2.5:3b` asked the calculator for
`1234 * 678`. The platform did its part correctly:
- the tool computed exactly what was requested;
- the answer used the tool's result.

The local `llama3.2:3b` judge then scored the answer 0, explaining: "The
answer is incorrect because the multiplication is by 5678, not 678." This
is recorded as a model error, not a platform result.

## In the browser (real models)

Run with `E2E_REAL_MODEL=qwen2.5:0.5b npx playwright test real-model journey`.

- **`real-model.spec.ts`:** a run started from the builder shows the model,
  real usage, and "free · local" for cost. An agent pinned to `qwen2.5:3b`
  decides to call the calculator.
- **`journey.spec.ts`** walks a new developer's first session:
  1. sign up, then build on the canvas: an agent pinned to an installed
     model with JSON output, a router with two renamed branches, and a
     tool-using agent;
  2. set token and time limits; validate; save;
  3. run, and watch the nodes;
  4. inspect the model, tool, branch, tokens and latency;
  5. evaluate with the local judge;
  6. replay; compare;
  7. cancel a second run;
  8. sign out and back in.

## Reference workflows (re-checked, not re-recorded)

`run_reference_workflows.py --out <file>` re-ran all three without
replacing the dated recording shown on `/demos`.

| Workflow | Result |
|---|---|
| A. Support triage (Ollama) | 8/8 completed, 6/8 queues right, 0 duplicate tickets. Tickets and notifications only on the technical and billing branches |
| B. Invoices (Ollama) | Field accuracy 1.0; 1 of 6 escalated to the strong model |
| C. Crash recovery (mock provider, real SIGKILL) | Completed on attempt 2 with 1 ticket. Only the in-flight step re-ran |

Model accuracy varies between runs: the 2026-12-01 recording had 4/8 for A.

## What this does not show

- Small local models make mistakes, as the calculator example shows.
  Platform correctness is not model quality.
- Latency figures are from one laptop with warm models.
- The adaptive router is not shown to beat always-strong; see
  [../routing.md](../routing.md) for the measured comparison.
