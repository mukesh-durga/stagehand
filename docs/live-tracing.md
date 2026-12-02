# Live tracing: delivery contract and execution view

This page covers how a run's trace events reach the browser, and what the run
page and the builder show. Phase 22 introduced most of it.

## Where events live

| Store | Written by | Holds | Used for |
|---|---|---|---|
| Redis list `run:<id>:events` | worker `LivePublisher` (async, ordered, bounded) | events in emission order; expires `LIVE_EVENTS_TTL_SECONDS` (15 min) after a terminal/pause event; a later connect gets `end` or `stream_reset` and reads the trace store | live streaming (WebSocket) |
| ClickHouse `trace_events` (or the Postgres sink) | worker `BatchingWriter` (≤ 500 ms batches) | every event, durably | history (`GET /runs/{id}/trace`), analytics, diff |

The live list is **best-effort**. The publisher drops events when its
10 000-event buffer is full, and skips them when Redis is down. In both cases
it counts what it lost. The trace store is the record.

## WebSocket `WS /ws/runs/{run_id}`

**Authentication:** the access token is sent as the subprotocol
(`["bearer", <jwt>]`). The session is re-checked every 30 s (Phase 20).

### Messages

| Message | Meaning |
|---|---|
| `{"type": "connected", "after": n}` | accepted; streaming from list index `n` |
| a trace event, plus `stream_offset` | the event and its index in the live list |
| `{"type": "stream_reset", "after": 0}` | the list was recreated (expired, Redis restarted); streaming restarts at 0 |
| `{"type": "paused", "status": "needs_reconciliation", "after": n}` | the run is paused for reconciliation; the socket closes |
| `{"type": "end", "status": s, "reason": r}` | the run finished but its terminal event is not in the list, or the session ended (then close code 4401) |

The socket closes after `run_completed`, `run_failed`, or `run_cancelled`.
Close code `4404` means the run is missing or not yours.

### Reconnecting

The client reconnects with:

```
?after=<last stream_offset + 1>&last_event_id=<id of that event>
```

The server checks that the element before `after` is still that event. If it
isn't, the list was recreated, and the server sends `stream_reset` instead of
silently waiting at a stale offset. While streaming, the server applies the
same check to the element before each new read.

**Guarantees:**

- **At-least-once from the live list:** the client drops duplicates by
  `event_id`.
- **No silent gaps:**
  - Each worker attempt numbers its events `seq = 1, 2, 3, …` under its
    `fencing_token`, so a hole is visible (`missingEventCount`).
  - When the stream ends, pauses, or resets, the client re-reads the stored
    trace and merges it. The re-read waits 1.5 s for the history writer.
  - Anything the live list lost is filled from the trace store.
- **No guarantee from the live list alone:**
  - If both the live publisher and the trace store lost an event, it is gone.
    The view reports the gap; it does not hide it.

### Reconciliation is a pause, not an end (audit A-TR-4)

Before Phase 22, the socket closed on `run_needs_reconciliation`, and a viewer
had to reload to see the rest. A fresh viewer of a resumed run also stopped at
the old pause.

Now:

- **Run still paused:** the server sends `paused` and closes. The client keeps
  its offset. The run page resumes the stream as soon as the run is resumed.
- **Pause event followed by later events:** the server streams past it.
- **Pause is the newest event, but the run is `queued`/`running` again:** the
  server keeps streaming.

Verified on the local stack (`mock_send_notification` with
`simulate: lost_response`):

1. The run paused.
2. The receipt was resolved and the run resumed.
3. The stream continued from offset 8 with 0 duplicates and reached
   `run_completed`.
4. A fresh viewer replayed past the pause to the end.

## Stored trace `GET /runs/{run_id}/trace`

- **Ordering:** ordered by `(timestamp, seq)` and de-duplicated by `event_id`.
- **Paging:** `offset` and `limit` (≤ 20 000) select a window.
  - `X-Trace-Total` always carries the full count.
  - `X-Trace-Truncated` is set when events remain after the page.
- **The run page:** loads pages of 2 000 and stops at 100 000 events, saying
  so. Memory is the limit, not correctness.

## The execution view (web)

The trace model in `lib/runTrace.ts` is pure and unit tested:

- `TraceLog`: an append-mostly, de-duplicated, ordered log. Its timestamps
  parse to microseconds, because the store and the stream format them
  differently.
- `reduceNodeStates`: per-node state, covering:
  - phase, starts (restarts after recovery), latency;
  - models, routing decision, fallback, retries;
  - branch decision, skip reason;
  - agent steps, and each tool call's outcome (completed, failed, reused,
    rejected, needs reconciliation).
- `executionSummary`:
  - wall time, queue wait;
  - peak parallel nodes, parallelism (node time ÷ wall time);
  - model, tool, and agent counts; retries, fallbacks, recoveries;
  - reused checkpoints and receipts;
  - tokens and cost by model; the slowest nodes.
- `explainRun`: why the run ended as it did, then the decisions that shaped
  it. It uses only recorded facts.

| Question | Where the answer comes from |
|---|---|
| Why did it fail? | the first non-cancel `node_failed` (node, error, retries, fallback tried), the termination reason |
| Why was it cancelled? | `cancel_requested_at`, `run_cancelled`, nodes finished before the stop |
| Why was it recovered? | `run_recovered`: attempt, reused checkpoints |
| Why did it exceed a budget? | `budget_exceeded`: kind, requested, available, limit |
| Why did it enter reconciliation? | `tool_reconciliation_required` per tool / receipt |
| Why this model? | `routing_decision` (policy, reason), `fallback_used` (primary error) |
| Why was a branch skipped? | `branch_selected` (conditions evaluated, default used), `node_skipped` |

`RunTraceFeed` (`lib/runTraceFeed.ts`) merges history and live events, and
applies them **at most once per animation frame**. `useRunTrace` adapts it to
React.

**Run page:**

- streams while the run is queued or running, with a status pill (live /
  reconnecting / paused / disconnected + retry);
- re-reads the run record every 4 s for status and budget;
- shows:
  - "What happened" and the execution summary (recomputed at most every
    500 ms while live);
  - node lanes on a shared time axis (overlap = parallel branches; ↻ marks
    restarts);
  - a node detail panel (routing, branch conditions, agent steps, tool calls);
  - a paged, filterable timeline.

**Builder:**

- node badges and edges update once per frame;
- the branch a router took is highlighted; branches not taken, and edges into
  skipped nodes, are dashed and dimmed;
- edges into running nodes are animated.

**Scale:** see the measurements in [performance.md](performance.md#frontend).
