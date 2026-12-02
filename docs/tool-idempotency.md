# Tool Safety, Idempotency and Reconciliation

Durable execution ([durable-execution.md](durable-execution.md)) is
at-least-once for steps that were in flight when a worker died. That is fine for
read-only tools. It is dangerous for tools that change the world. This layer
makes repeated execution of side-effecting tools safe, and says plainly when
safety cannot be guaranteed.

## Tool metadata

Every tool in `apps/worker/worker/tools/` declares:

| Field | Meaning |
|---|---|
| `input_model` / `output_model` | Pydantic schemas. Invalid input fails permanently before execution; output is validated before it enters the workflow |
| `side_effect` | `false` = read-only or pure |
| `idempotency` | `natural` (read-only), `transactional` (local effect committed with its receipt), `key` (target deduplicates by our key), `none` |
| `reconciliation` | `not_needed`, `lookup` (target can be queried), `manual` (human decides) |
| `timeout_ms`, `max_retries` | Defaults; node config may override (retries capped at 5) |

Error classes decide retries: `ToolInputError` and `ToolExecutionError` are
permanent (no retry). `ToolTransientError` is retried with backoff.
`ToolAmbiguousError` and timeouts mean the outcome is unknown.

The catalog (`GET /tools`) is generated from the registry into
`apps/api/app/data/tool_catalog.json`. A worker test fails if the file drifts from the
registry. There are no shell, network or code-execution tools.

| Tool | Side effect | Idempotency | Reconciliation |
|---|---|---|---|
| `calculator` | no | natural | — |
| `mock_search` | no | natural | — |
| `mock_create_ticket` | yes (local `mock_tickets` table) | transactional | not needed |
| `mock_send_notification` | yes (local `mock_notifications` table, no dedup) | none | manual |

## Idempotency keys and receipts

- **Logical invocation** = `(run_id, node_id, call_index)`.
  Key = `stagehand:{run_id}:{node_id}:{call_index}`. Worker ids, fencing tokens
  and attempt numbers are never part of the key, so every retry, recovery and
  duplicate delivery of a step maps to the same key.
- **`tool_receipts`** (migration 0013) has a unique `idempotency_key`. Each row
  records:
  - `input_fingerprint` (SHA-256 of the canonical JSON input) and the input;
  - `state` (`started` / `succeeded` / `failed` / `unknown`);
  - the result and `external_receipt_id`;
  - `attempts_json` (worker, fencing token and status per attempt);
  - `reconciliation_state` (`not_required` / `required` / `resolved`) and who
    resolved it, when, and why.
- The key is **propagated to the target**. `mock_tickets` stores it in its own
  unique column, as a real API would receive an `Idempotency-Key` header.

## Guarantees by class (`worker/tools/receipts.py`)

| Class | Mechanism | Guarantee |
|---|---|---|
| transactional | Receipt row locked `FOR UPDATE`, effect performed, receipt marked `succeeded`, all in **one fenced transaction** | Exactly one effect per logical invocation within Postgres. A crash before commit leaves neither row; after commit the stored result is reused. Concurrent executors serialize on the row lock. A stale worker (lost lease) cannot commit |
| key | The same key is re-sent; the target deduplicates | As strong as the target's deduplication contract |
| lookup | Unknown outcome → after the previous attempt's deadline (+ clock skew), ask the target (`reconcile`); reuse what it found, else re-execute | As strong as the target's lookup, **and** its enforcement of `X-Request-Deadline` (A-TL-7, Phase 25: [integrations.md](integrations.md#deadlines-and-why-lookups-wait-a-tl-7)) |
| none | Unknown outcome → **not retried**; receipt `unknown`, reconciliation `required`, run → `needs_reconciliation` | No duplicate *automatic* retry. A human decides; no exactly-once claim |

An outcome is "unknown" when any of these happens:

- the worker died between `started` and the settlement;
- the call timed out;
- the response was lost (`ToolAmbiguousError`);
- the same invocation reappears with **different input** while an earlier
  attempt's outcome is unknown. That can happen if a non-deterministic upstream
  step was re-executed.

Errors that are definitely free of effects (`ToolTransientError`,
`ToolExecutionError`) mark the receipt `failed`. The next attempt may execute.

## Reconciliation workflow

1. The run pauses in `needs_reconciliation`. It is acknowledged on the queue,
   and the trace shows `tool_reconciliation_required` and
   `run_needs_reconciliation`.
2. `GET /runs/{id}/tool-receipts` lists the receipts. The run detail page shows
   **It happened / It did not happen** buttons. **It happened** asks for the
   result observed in the target system. The form is pre-filled with the
   tool's required output fields, taken from the call's input where the names
   match.
3. `POST /runs/{id}/tool-receipts/{rid}/resolve` with
   `{"outcome": "succeeded"|"failed", "result"?, "note"?}`:
   - `succeeded`: the step reuses the recorded or operator-supplied result, and
     the effect is not repeated.
     - The result must satisfy the tool's output schema; otherwise the API
       returns **422** and names the missing or invalid fields.
     - Phase 23: before this check, a resolution without a result was stored
       as `{"resolved_by_operator": true}`. The resumed run then failed
       output validation, so the run ended `failed` after the operator had
       confirmed the effect happened. A browser test found this.
   - `failed`: the operator confirmed nothing happened, so the step may execute
     once more.
4. `POST /runs/{id}/resume` is refused (409) while any receipt is unresolved.
   Once all are resolved, the run is re-queued through the outbox, and
   completed steps are reused from checkpoints.

## Recovery policy after this phase

Automatic crash recovery is enabled for every workflow. The receipt guard
decides per invocation:

- read-only, transactional, key and lookup tools recover automatically;
- `none`-class tools pause the run for a human whenever an outcome is
  uncertain.

## Test evidence

`apps/worker/tests/test_idempotency.py` (11 tests, real Redis + Postgres):

- Ticket created once, and the key is propagated to the target system.
- Crash **after the ticket committed, before the step checkpoint**: recovery
  re-runs the step, reuses the receipt, and **1 ticket** exists.
- Crash **inside the transaction before commit**: 0 tickets and 0 receipts;
  recovery creates exactly 1.
- Two concurrent executors of one invocation: 1 effect and 1 reuse.
- A stale worker (lease taken over) cannot perform the transactional effect.
- Lost response from the notification service: the run pauses; resolving it as
  succeeded, then resuming, leaves **1 notification**.
- Crash after send, before settlement: recovery does **not** resend (1
  notification); reconciliation is required.
- Resolved as failed: the step executes again (0 → 1 notification).
- Transient failures are retried 3 times with no effect; the receipt records
  each attempt.
- Changed input with an unknown prior outcome: reconciliation is required.
- Invalid input: no receipt, no effect.

**Mutation check.** Replacing the "unknown outcome → reconcile" rule with a
blind retry makes `test_crash_mid_call_is_not_blindly_retried` and
`test_resolved_as_failed_allows_execution` fail.

API: `apps/api/tests/test_reconciliation.py` (5 tests).

## Limitations

- **Demo targets are local.** "External" systems are local tables; no real
  third-party API is called.
- **`call_index` is always 0.** Each tool node makes one call today. Agents that
  call tools in a loop (Phase 6) assign increasing call indices.
- **Operator identity.** `resolved_by` is the resolving user's email.
- **Replay repeats side effects.** A replay is a new run with a new `run_id`,
  so its idempotency keys differ and side-effecting tools execute again (a
  second ticket, a second notification). Replay is a re-execution, not a
  re-read. (Audit A-TL-2.)
- **Resolve only while paused.** Receipts can be resolved only while the run
  is `needs_reconciliation`, never while a worker may still have an attempt in
  flight (audit A-TL-5).
- **Effect recorded before output validation.** If an external call returns
  but its response fails the output schema, the receipt is still `succeeded`
  (the effect happened) and the node fails; recovery never re-sends it
  (audit A-TL-1).
