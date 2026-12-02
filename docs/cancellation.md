# Cancellation and in-flight calls (Phase 17)

Python cannot kill a thread. Before Phase 17, two things happened to a model or tool
call when its run was cancelled, lost its lease, or hit a timeout:

- **The call's thread was abandoned.** It kept running, and the provider kept
  generating. On a local server that runs one request at a time, the next
  request then had to wait for that generation to finish.
- **A timed-out transactional side effect could still commit later**
  (audit A-TL-4). The node failed, and the abandoned transaction then created
  the ticket and a `succeeded` receipt.

Phase 17 makes calls interruptible where that is safe. It deliberately leaves
alone the calls where interrupting would make the outcome unknown.

## Mechanism

| Piece | What it does |
|---|---|
| `CallScope` (`worker/engine/call_scope.py`) | One per attempt, installed thread-locally in the attempt's thread by `RetryManager`. Code that can interrupt its own I/O registers an aborter with `current_scope().on_abort(fn)`. |
| `RetryManager` | Waits for the attempt in 50 ms slices. When the run's `cancel_event` is set (user cancel or lost lease, `Lease.halt`), or the attempt's deadline passes, it calls `scope.abort(reason)`, then waits up to `abort_grace_s` (0.5 s) for the attempt to end. Retry backoff waits on `cancel_event`, so a cancel during a 5 s backoff returns at once. Cancelled or aborted attempts are never retried. |
| Ollama provider | The transport is `http.client`. The aborter calls `shutdown(SHUT_RDWR)` on the socket, so the blocked read fails immediately and the server sees the disconnect. |
| Mock provider | Its simulated delay is an abortable wait, so tests exercise the same path. |
| Metering | An aborted call is **charged its full reservation** (`cost_source="aborted_conservative"`). The provider may have done and billed part of the work, and the client cannot know how much. |
| Metrics | `stagehand_calls_aborted_total{reason}` and `stagehand_calls_abandoned_total`. An abandoned call is an attempt that did not end within the grace period, usually because the code it runs registers no aborter. |
| Step boundaries (Phase 21) | Every fenced transaction reads `cancel_requested_at` under the run's row lock and latches it on the lease. A checkpointed step re-checks it atomically when it starts (`node_started` refuses with `CancelRequestedError`), so no step starts once cancellation is recorded. The scheduler's own read is skipped when a fenced write has just observed the flag; it still reads on its 1 s wake-ups while steps run. The free `input`/`output` steps have no fence. A cancel landing in the microseconds before the final `output` step can therefore let the run complete, the same outcome as a cancel landing during that step, which was already possible. |

## Policy: what gets interrupted

| Call | On cancel / lease loss | On timeout | Why |
|---|---|---|---|
| Model call (agent node, agent loop) | aborted (socket closed) | aborted | Interrupting has no external effect beyond partial compute, which is charged in full. |
| Read-only tool | the run stops waiting; the tool is aborted if it registers an aborter, otherwise counted as abandoned | same | No external effect. The MVP tools are local and finish in milliseconds. |
| Side-effect tool, idempotency `transactional` (`mock_create_ticket`) | **not interrupted** | Runs inline, bounded **inside Postgres** by `SET LOCAL statement_timeout`. On timeout (SQLSTATE 57014) the transaction rolls back and the call fails as `ToolTransientError("… rolled back, no effect")`. | The database decides atomically whether the effect happened. Nothing can commit after the node has failed. |
| Other side-effect tools (`key`, `none`, `lookup`) | **not interrupted** | thread timeout, as before | Cutting off an external call mid-flight leaves its outcome unknown. Letting it finish means the receipt records what actually happened, so recovery or replay never has to guess. |

When a parallel branch fails, its siblings' model calls are now aborted
instead of running to completion. Their side effects still run to completion.
`test_branch_failure_cancels_unstarted_work` was updated for this policy
(assertions strengthened, not removed), and
`test_side_effect_in_flight_is_not_interrupted_when_a_sibling_fails` pins the
side-effect half.

## Measurements

### Does closing the connection stop Ollama?

`benchmarks/cancel_bench.py` was run against real Ollama with `qwen2.5:0.5b`,
`OLLAMA_NUM_PARALLEL=1`, and generations of 1500 tokens. Each repetition does
three things:

1. **full:** lets one long generation finish.
2. **abandon (old behaviour):** gives up on the call after 1.5 s without
   closing it, then times a 1-token probe request.
3. **abort (Phase 17):** cancels through `RetryManager` after 1.5 s, then
   times the same probe.

Because the server runs one request at a time, the probe latency shows
whether the cancelled generation was still running.

| Run (file) | Reps | Full generation | Probe after abandon | Abort: call returned after cancel | Probe after abort |
|---|---|---|---|---|---|
| `results/cancel-qwen2.5_0.5b-20261201-run2.json` | 6 | median 28.1 s | median 25.4 s | median 0.024 s (max 0.063 s) | median 0.037 s (max 0.041 s) |
| `results/cancel-qwen2.5_0.5b-20261201-run1.json` | 3 | median 26.9 s | median 23.0 s | 0.040–0.041 s | 0.035 s, 0.045 s, **13.4 s** |

Idle probe latency was 0.02 s. After an abandoned call, the probe waited for
roughly the rest of the generation. After an abort, the probe was back at idle
latency in 8 of 9 repetitions. A separate scratch probe saw the same thing for
both streaming and non-streaming requests: about 27 s of generation was
followed by a 0.18–0.25 s probe after the disconnect. The Ollama server log
records the stop (`srv stop: cancel task`).

**Caveat (contention):** these runs used a shared `ollama serve`. During the
session, another local project's evaluation was found sending requests to the
same server. Its requests can only delay a probe, never speed one up, so the
fast abort figures stand. The single 13.4 s probe (run 1, rep 0, which also
had the slowest idle probe at 0.53 s) and the spread of full-generation times
may be contention; the cause was not established. These are 9 repetitions on
one small model, on one machine.

### Correctness tests (`tests/test_cancellation.py`, 9 tests)

| Behaviour | Test | Without the fix |
|---|---|---|
| A cancel aborts an in-flight attempt in under 1 s, with no abandoned thread | `test_cancel_aborts_an_in_flight_attempt_promptly` | |
| A timeout aborts instead of abandoning | `test_timeout_aborts_the_attempt_instead_of_abandoning_it` | |
| An attempt that ignores the abort is counted as abandoned | `test_an_attempt_that_ignores_the_abort_is_counted_as_abandoned` | |
| A cancel interrupts the retry backoff | `test_cancel_interrupts_a_retry_backoff_wait` | |
| Ollama: the server sees the disconnect | `test_cancelling_an_ollama_call_closes_the_connection` (fake server, `MSG_PEEK`) | |
| An aborted call is charged in full, with no reservation left outstanding | `test_an_aborted_model_call_is_charged_conservatively` | |
| A user cancel ends a run with a 20 s model call in under 5 s, and the call itself was aborted | `test_user_cancel_interrupts_a_long_model_call` | took 6.1 s, call ran on |
| A-TL-4: a timed-out transactional effect cannot commit later | `test_transactional_side_effect_timeout_cannot_commit_later` | ticket committed for a failed node (count 1) |
| A side effect in flight is not cut off when a sibling fails | `test_side_effect_in_flight_is_not_interrupted_when_a_sibling_fails` | receipt left `started` (outcome unknown) |

The "Without the fix" column was measured by temporarily reverting the fix
and re-running the test.

## Limits

- **Partial compute is billed but not measured.** The charge is the full
  reservation, a conservative upper bound, not the provider's actual usage.
- **Commercial providers are not covered.** Only Ollama and the mock provider
  register aborters. A provider without one falls back to the old behaviour:
  after the 0.5 s grace period the call is abandoned and counted. No
  commercial provider is configured in this project.
- **Non-transactional side effects are bounded only by their thread
  timeout.** A slow external call can therefore delay a cancel by up to its
  timeout. That is the price of knowing its outcome.
- **The grace period is a heuristic.** 0.5 s is about eight times the
  slowest abort measured (0.063 s).
