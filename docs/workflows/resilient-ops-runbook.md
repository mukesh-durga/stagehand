# C. Resilient Ops Runbook

**Problem.** An incident workflow must survive the machine running it dying
halfway through, without:

- repeating work that already finished;
- opening a second incident ticket;
- losing the trace.

## Graph

```mermaid
flowchart LR
  in[Alert] --> search["Runbook search<br/>mock_search"]
  in --> metrics["Read metrics<br/>agent"]
  search --> plan["Remediation plan<br/>agent"]
  metrics --> plan
  plan --> ticket["Incident ticket<br/>mock_create_ticket (idempotent)"]
  ticket --> summary["Status update<br/>agent"]
  summary --> out[Done]
```

## What the demo does

1. Start the API and 2 worker processes. The mock provider takes 1.5 s per
   call. Leases: TTL 6 s, heartbeat 2 s.
2. Create a run.
3. As soon as the first step (`search`) is checkpointed, **SIGKILL the worker
   holding the lease**. It finds that worker's pid from the run's
   `lease_owner`.
4. Let the surviving worker recover the run. Then call
   `POST /runs/{id}/replay` and `GET /runs/{id}/diff/{replay}`.

## Expected behavior

The second worker:

- reclaims the message after the lease expires;
- acquires the run with fencing token 2;
- reuses the completed `search` checkpoint;
- re-executes only the step that was in flight;
- creates exactly one ticket.

The replay runs the same version and input; the diff shows no behavioral
change.

## Actual behavior (run 2026-12-01)

| Observation | Value |
|---|---|
| Killed | worker pid 1 of 2, with `search` completed and `metrics` in flight |
| Final status | **completed**, `attempt_count = 2` |
| Step attempts | `search` 1 (reused), **`metrics` 2** (in flight at the kill, re-executed), `plan` 1, `ticket` 1, `summary` 1 |
| Tickets | **1** (`mock_create_ticket` receipt: succeeded, 1 attempt) |
| Trace | 32 events, including `run_recovered` and `checkpoint_reused` |
| Kill → completion | 13.1 s: about 6 s for the lease to expire, plus the remaining steps at 1.5 s each, plus reclaim |
| Replay | completed, linked through `replay_of_run_id` |
| Diff (original vs replay) | no status, model, tool, retry or fallback change; latency −8.3 s (the replay had no crash); output tokens −3 |

## Guarantees exercised

| Property | Evidence |
|---|---|
| At-least-once delivery, deduplicated | The killed worker's message was reclaimed. A duplicate would have been acknowledged without work |
| Fencing | The dead worker can't write after the takeover (tested in `test_durable.py::test_stale_worker_cannot_write_after_takeover`) |
| Checkpoint reuse | `search` was not re-run |
| No duplicate side effects | 1 ticket; transactional receipt |
| Complete history | Both attempts' events appear in the trace |

## Limitations

- **One kill, one timing.** A single kill at one point (after the first
  checkpoint). The benchmark suite covers more kill timings, 3 repetitions
  each ([experiments.md](../experiments.md)).
- **Recovery time is set by the lease TTL.** Production defaults (30 s TTL)
  recover more slowly than this demo's 6 s.
