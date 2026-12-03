# Parallel DAG Scheduling and Back-Pressure

## Scheduler

`apps/worker/worker/engine/orchestrator.py` → `execute_graph`

- **Validation:** cycle detection uses Kahn's algorithm (`execution_planner`).
  It runs before the scheduler starts.
- **Ready set:** a node becomes ready when every predecessor has completed.
  Ready nodes start in **declaration order**, so tie-breaking is deterministic.
- **Bounded concurrency:**
  - each run uses a thread pool of `max_concurrency` (run config, default 4,
    API range 1–16);
  - a process-wide semaphore (`WORKER_MAX_CONCURRENT_NODES`, 16) caps node
    threads across all runs in a worker process;
  - per-provider semaphores (`OLLAMA_MAX_CONCURRENCY` 2,
    `OPENAI_MAX_CONCURRENCY` 8, default 64) cap simultaneous model calls.
- **Fan-out / fan-in:**
  - a node with several predecessors receives
    `{predecessor_id: output, ...}` in edge order;
  - with one predecessor, it receives that output;
  - output nodes are returned in declaration order, so results are identical at
    concurrency 1 and 4 (tested).
- **Single writer:**
  - checkpoints, step counting, budget pre-checks and output bookkeeping run on
    the scheduler thread; node threads only execute;
  - any database access from a node thread (UCB statistics, side-effect
    receipts, budget persistence) goes through `context.db_call` or
    `RunStore.run_fenced`, which hold the run store's lock (audit S1: the
    final `session_scope` commit/close does not take that lock, and a node
    thread abandoned at the deadline can still be running then — see Phase 15);
  - the trace emitter serializes emission with a lock and stamps a per-run
    `seq` (in `metadata_json`), which records the true emission order across
    branches.
- **Shared budget:** all branches reserve from one lock-guarded ledger
  ([budgets.md](budgets.md)).

### Failure, cancellation and deadlines

| Trigger | Behavior |
|---|---|
| A node fails | **Fail-fast**: no new nodes start; `cancel_event` is set. In-flight siblings get a grace period, at most 5 s and never past the deadline. They finish and are checkpointed, or stop at their next check. The first failure is raised (`termination_reason=node_failed`) |
| User cancel (`POST /runs/{id}/cancel`) | Queued and paused runs: cancelled immediately. Running runs: `cancel_requested_at` is set. Two things then notice it: the lease heartbeat (which sets `lease.halt`, the run's `cancel_event`), and the scheduler, which wakes at least every second even while nodes run. In-flight nodes stop at their next model or tool call instead of finishing the step (Phase 15, audit A-DX-4). The run ends `cancelled` and emits `run_cancelled` |
| Deadline (`max_runtime_seconds`) | Waits are bounded by the remaining runtime. On expiry, in-flight work is abandoned at once (`max_runtime_exceeded`) |
| Lease lost / graceful shutdown | As in [durable-execution.md](durable-execution.md), checked every scheduling iteration |

In-flight nodes check `cancel_event` before every model call, tool call and
side effect. Python cannot kill threads, so a node already inside a provider
call finishes that call; its timeout bounds how long that takes.

**Partial branch failure.** The run fails. Completed sibling outputs are
durable checkpoints, so `replay` starts fresh and a recovered attempt reuses
them. Conditional skipping (Phase 8) is the only way a branch is legitimately
not executed.

## Back-pressure

### Admission control (API)

`run_service._admit` runs inside the run-creating transaction, under a
Postgres advisory lock (`pg_advisory_xact_lock`). The count-then-insert is
therefore atomic across API replicas; a test fires 6 concurrent requests at 1
free slot, and exactly 1 is admitted. Two limits apply:

- `MAX_INFLIGHT_RUNS` (200): queued + running, global;
- `MAX_ACTIVE_RUNS_PER_WORKFLOW` (50): fairness, so one workflow cannot take
  the whole queue.

A refused request returns **HTTP 429** with a `Retry-After` header and a
structured body: `error`, `scope`, `depth`, `capacity`, `retry_after_seconds`,
`message`. The builder shows "rejected: queue full". Replays go through the
same admission control.

### Worker-side limits

- `WORKER_MAX_CONCURRENT_RUNS` (default 1): runs one worker process executes at
  once. At capacity the worker stops reading from the stream, so messages stay
  queued for other workers.
- **Retries:**
  - per call: `maxRetries`, capped at 5;
  - per run: `MAX_RETRIES_PER_RUN` (20), a shared budget, so a degraded
    provider cannot cause a retry storm across branches;
  - backoff is exponential with jitter, and any single wait is capped at 30 s.
- **Provider rate limits:** `ModelRateLimitError` carries `retry_after_s`. The
  retry waits at least that long, and a process-wide cooldown makes every
  thread calling that provider wait too.

### Saturation metrics

`GET /ops/queue` returns run counts by state, capacity and saturation
(active / max), and stream length, pending, lag, consumers and dead-letter
length.

## Test evidence

`apps/worker/tests/test_scheduler.py` (13 tests),
`apps/worker/tests/test_parallel_durable.py` (2) and
`apps/api/tests/test_backpressure.py` (8) cover:

- diamond fan-in ordering (by `seq`);
- deterministic outputs at concurrency 1 vs 4;
- per-run, process and provider concurrency caps (peak concurrency measured);
- fail-fast with unstarted nodes never started;
- user cancellation;
- deadline abandonment (< 2.5 s for a 1 s budget against a 3 s step);
- Retry-After honored;
- the run retry budget;
- crash recovery mid-parallel (completed sibling not re-executed);
- three runs overlapping in one worker;
- 429 + Retry-After, capacity release, replay admission, admission atomicity
  under 6 concurrent requests;
- cancel semantics;
- the saturation endpoint.

**Wall-clock check (controlled mock latency, one data point per test run).**
Four independent branches of 300 ms each finish in ≥ 1.2 s at concurrency 1.
At concurrency 4 they take less than half that. The test asserts this ratio;
measured distributions are in [experiments.md](experiments.md) (Phase 5).

## Small CPU-only hosts (Phase 58)

The target deployment is one small ARM VM with no GPU. All of these controls
live in Stagehand's own configuration. None changes the Ollama server's
settings; the deployment's own Ollama container gets
`OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` in its compose file.

| Control | Setting | Free-tier value |
|---|---|---|
| Runs per worker process | `WORKER_MAX_CONCURRENT_RUNS` | 1 |
| Parallel branches per run | `DEFAULT_RUN_CONCURRENCY` | 2 |
| Hosted text calls at once (per worker) | `OLLAMA_MAX_CONCURRENCY` | 1 |
| Vision, whisper and OCR at once | `VISION_MAX_CONCURRENCY`, `WHISPER_MAX_CONCURRENCY`, `OCR_MAX_CONCURRENCY` | 1 each |
| Context window per call | `OLLAMA_NUM_CTX` (new) | 4096 |
| Text-model residency after a call | `OLLAMA_KEEP_ALIVE` (new); vision uses `VISION_KEEP_ALIVE` | `5m` |
| Generated tokens per call | `MAX_OUTPUT_TOKENS` (new; caps every provider) | 512 |
| Start no new run below this much free memory | `MIN_AVAILABLE_MEMORY_MB` (new; Linux) | 1200 |
| Page renders, child memory | `OCR_MAX_SIDE` 4000 and a 25 Mpx ceiling; `PROCESSOR_MEMORY_LIMIT_MB` | 1536 |
| Admission (runs in flight, per user, per workflow) | `MAX_INFLIGHT_RUNS`, `MAX_ACTIVE_RUNS_PER_USER`, … | 4 / 1 / 2 |

Per-process limits multiply by the number of worker processes. The free-tier
profile runs **one** worker, so they are also the host-wide limits.

**Routing order.** Each step applies these checks in turn:

1. Capability: the model must have the capability verified.
2. Availability: the model must be installed.
3. Authorisation: free models, or the user's own key per resource mode.
4. Quota.
5. Only then the adaptive policy picks among the remaining candidates.

Vision, document and transcription steps never use the bandit, and no step
drops a modality to make a request fit. Running out of free quota moves a
step to the user's own key only in `auto` mode, only with a key that allows
auto-routing, and the switch is traced as `resource_switched`. Free usage
never moves to a platform-paid provider: a shared deployment refuses to start
with a platform OpenAI key (Phase 57).

**Model sizes** (installed Q4_K_M builds, on-disk size from Ollama; resident
memory is similar, plus the context cache):

| Model | Role | Size |
|---|---|---|
| qwen2.5:0.5b | cheap text | 0.40 GB |
| qwen2.5:3b | strong text | 1.93 GB |
| qwen2.5vl:3b | vision | 3.20 GB |
| nomic-embed-text | embeddings | 0.27 GB |
| whisper.cpp ggml-base | speech | 0.15 GB (mmap) |

**Model switching costs latency.** With one model resident, a workflow that
alternates between models (for example vision, then the strong text model)
reloads a model at each switch. On the M3 Pro (Metal), the same vision
question took 6.6 s warm and up to 20.5 s when the model had to load. That is
the spread of `vision_qa` latencies in
`apps/worker/evals/multimodal/results/20261203T060024Z/raw.jsonl`. **CPU-only
latency has not been measured.** Expect loads and inference to be several
times slower on a 2-OCPU ARM VM. Measure there before publishing numbers. To
reduce reloads, keep workflows on one text model where possible (set
`CHEAP_MODEL_NAME` and `STRONG_MODEL_NAME` to the same model on the smallest
hosts) and raise `OLLAMA_KEEP_ALIVE` only if memory allows.
