# Architecture

Stagehand is an **LLM orchestration runtime with execution tracing and adaptive
model routing**. You design multi-step agent workflows on a canvas; Stagehand
runs them on distributed workers. Every step is durable and observable, and
each step's model choice is tuned from evaluation feedback.

This document covers the components, the seven core mechanisms (each with a
diagram), the design decisions and their trade-offs, and an honest breakdown
of what is implemented, validated, simulated or out of scope. Detailed
references:

- [durable-execution.md](durable-execution.md)
- [tool-idempotency.md](tool-idempotency.md)
- [scheduling.md](scheduling.md)
- [router.md](router.md)
- [budgets.md](budgets.md)
- [evals.md](evals.md)
- [eval-suite.md](eval-suite.md)
- [observability.md](observability.md)
- [security.md](security.md)
- [performance.md](performance.md)
- [scalability.md](scalability.md)
- [integrations.md](integrations.md)
- [experiments.md](experiments.md)
- [runbooks.md](runbooks.md)

## Components

| Component | Tech | Responsibility |
|---|---|---|
| Web app | React 18, TypeScript, Vite, React Flow, Zustand, Tailwind, a token-based design system ([design-system.md](design-system.md)) | Landing page, dashboard, builder (including router branches), live trace, run debugger (story, graph, calls, budget, recovery, receipts, reconciliation), diff, evals, model intelligence, demonstrations, ops. Pages are lazy-loaded; React Flow loads only with the builder or the debugger |
| API | FastAPI, Pydantic, SQLAlchemy, Alembic | Auth + tenant isolation, workflow CRUD + validation, run admission (back-pressure), evals + routing feedback, reconciliation, traces, WebSocket, `/metrics` |
| Worker(s) | Python processes, custom engine | Consume the run stream, hold leases, schedule the DAG in parallel, call models and tools, checkpoint, emit traces |
| PostgreSQL | 16 | Source of truth: users, workflows/versions, runs (state machine, leases), checkpoints, tool receipts, evals, routing stats, usage; trace fallback store |
| Redis | 7 | Run streams (standard and long lanes) + consumer group + DLQ, live trace lists, rate limits, worker registry, sweeper lock |
| ClickHouse | 24 | Trace history and analytics (batched inserts) |
| Model providers | Ollama (local, free), OpenAI (optional), mock | Behind one interface with pricing, usage and error classes |

## 1. System architecture

```mermaid
flowchart LR
  subgraph Browser
    UI[React app<br/>builder · run detail · ops]
  end
  subgraph API["API (FastAPI)"]
    REST[REST + auth<br/>ownership checks]
    ADM[Admission control<br/>advisory lock, 429]
    WS[WebSocket<br/>bearer subprotocol]
    EV[Evals + routing feedback]
    MET["/metrics"]
  end
  subgraph Workers["Worker processes (N)"]
    W1[Consumer + heartbeat<br/>+ outbox sweeper]
    ENG[Engine: DAG scheduler<br/>budget ledger · receipts]
  end
  PG[(PostgreSQL<br/>runs · checkpoints · receipts)]
  RS[(Redis<br/>stream · DLQ · live lists)]
  CH[(ClickHouse<br/>trace history)]
  LLM[[Ollama / OpenAI / mock]]

  UI -- REST + JWT --> REST
  UI -- WS --> WS
  REST --> ADM --> PG
  ADM -- XADD --> RS
  RS -- XREADGROUP --> W1 --> ENG
  ENG -- fenced writes --> PG
  ENG -- live events --> RS
  ENG -- batched --> CH
  ENG --> LLM
  WS -- read list --> RS
  EV --> PG
  REST -- trace --> CH
```

## 2. Workflow execution lifecycle

```mermaid
sequenceDiagram
  participant C as Client
  participant A as API
  participant P as Postgres
  participant R as Redis Stream
  participant W as Worker
  C->>A: POST /workflows/{id}/run
  A->>P: admit (advisory lock: global / workflow / user caps)
  A->>P: INSERT run (queued, dispatched_at = NULL), COMMIT
  A->>R: XADD job (long lane if the workflow's recent median run took ≥ 2 s)
  A->>P: dispatched_at = now()
  A-->>C: 201 {run_id}  (or 429 + Retry-After)
  W->>R: XREADGROUP (standard first; long when it is empty or its oldest job is due)
  W->>P: acquire lease (conditional UPDATE, fencing_token+1)
  loop each ready step (parallel, bounded)
    W->>P: checkpoint started (fenced)
    W->>W: reserve budget → call model/tool → reconcile
    W->>P: checkpoint completed + budget snapshot (fenced, one txn)
    W->>R: trace events (live)
  end
  W->>P: terminal state (fenced), lease cleared
  W->>R: XACK
  C->>A: WS /ws/runs/{id} (live) · GET /runs/{id} · /trace
```

## 3. Worker failure and recovery

```mermaid
sequenceDiagram
  participant A as Worker A
  participant P as Postgres
  participant R as Redis
  participant B as Worker B
  A->>P: lease (token 1), steps 1..k checkpointed
  A-->>A: crash (SIGKILL) during step k+1
  Note over P: lease expires (LEASE_TTL)
  Note over R: message idle > VISIBILITY_TIMEOUT
  B->>R: XAUTOCLAIM → message
  B->>P: acquire (token 2, attempt 2)
  B->>P: load checkpoints
  B->>B: reuse steps 1..k (checkpoint_reused), re-run k+1
  A--xP: late write by A? fence: token 1 ≠ 2 → rejected
  B->>P: complete (fenced) → XACK
  Note over B,P: lost XADD / lost message → outbox sweeper re-publishes from Postgres
```

## 4. Tool idempotency and reconciliation

```mermaid
flowchart TD
  S[Side-effecting tool step] --> K["key = stagehand:run:node:call_index<br/>(no attempt numbers)"]
  K --> T{idempotency class}
  T -- transactional --> TX["one fenced transaction:<br/>lock receipt → effect → receipt=succeeded"]
  TX --> D1[exactly one effect within Postgres]
  T -- key / lookup / none --> CL["claim receipt (fenced)"]
  CL --> ST{receipt state}
  ST -- succeeded --> RU[reuse result, no call]
  ST -- new / failed --> EX[call target]
  ST -- started / unknown --> AMB{class}
  AMB -- key --> EX
  AMB -- lookup --> LK[ask target] --> RU
  AMB -- none --> REC[reconciliation required<br/>run → needs_reconciliation]
  EX -- ok --> OK[receipt succeeded]
  EX -- definite failure --> FL[receipt failed → retry policy]
  EX -- ambiguous --> AMB
  REC --> H[operator: It happened / It did not happen] --> RES[resume run]
```

## 5. Parallel DAG scheduling with conditional routing

```mermaid
flowchart TD
  R[ready set: all predecessors resolved] --> L{active incoming edge?}
  L -- no --> SK[skip + checkpoint skipped<br/>mark outgoing edges inactive]
  L -- yes --> GATE{run limits ok?<br/>steps · runtime · budget · cancel · lease}
  GATE -- no --> STOP[fail-fast: cancel_event, finish/abandon in-flight]
  GATE -- yes --> POOL["thread pool (max_concurrency)<br/>+ process node slots + provider slots"]
  POOL --> DONE[result → checkpoint on scheduler thread]
  DONE --> RT{router?}
  RT -- yes --> ACT[activate selected branch edges only]
  RT -- no --> ALL[activate all outgoing edges]
  ACT --> R
  ALL --> R
  SK --> R
```

## 6. Adaptive model routing feedback loop

Details: [routing.md](routing.md).

```mermaid
flowchart LR
  N[adaptive agent step] --> P["policy per step: ucb1 / sliding-window / discounted / rule / fixed<br/>stats per (route key, policy)"]
  P -- "decision row (pending)<br/>+ routing_decision trace" --> CALL[model call]
  CALL -- "failed: reward 0 now<br/>unavailable: cooldown, no reward" --> LOG[(routing_decisions)]
  CALL -- completed: step latency, tokens --> LOG
  LOG --> EVAL["POST /runs/{id}/eval<br/>reference-based quality first"]
  EVAL --> RW["reward = 0.7·quality + 0.2·(1−step latency/8s) + 0.1·(1−step tokens/1000)<br/>once per decision (WHERE reward IS NULL)"]
  RW --> LOG
  LOG --> P
  EVAL -. no quality eval .-> NOUP[no update: missing ≠ neutral]
```

## 7. Trace ingestion and analytics

```mermaid
flowchart LR
  E["TraceEmitter (lock, seq, redaction)"] --> M[metrics.observe_event → Prometheus]
  E --> L["Redis list run:id:events<br/>(immediate; TTL 15 min after end)"]
  E --> B["BatchingWriter (100 events / 500 ms / terminal flush)"]
  B --> CH[(ClickHouse trace_events)]
  B -. no ClickHouse .-> PG[(Postgres trace_events_pg<br/>ON CONFLICT DO NOTHING)]
  L --> WS["WebSocket stream_offset · ?after=n&last_event_id<br/>(resume, reset detection, pause)"]
  CH --> API["GET /trace (ordered by ts, seq; de-duplicated)<br/>diff · evals · ops overview"]
  PG --> API
```

## Design decisions and trade-offs

| Decision | Why | Trade-off accepted |
|---|---|---|
| **Custom engine**, not LangGraph | Execution internals (leases, checkpoints, budgets, receipts, routing) are the product; they must be inspectable and testable | More code to own |
| **Redis Streams + consumer group** for runs | Explicit ack, pending-entry reclaim, delivery counts, DLQ; Redis is already required | At-least-once delivery, so deduplication is needed (leases) |
| **Two queue lanes, short-first with aging and a long-slot cap** (Phase 28) | Long runs no longer block short ones: short-run p99 queue wait 25–26 s → 3–4 s past the knee ([scalability.md](scalability.md)) | Long runs' p99 rose 7–34%; a weighted round-robin design measured worse and was dropped |
| **Postgres as the outbox and lease authority** | Run state, checkpoints and receipts commit in transactions with fencing; recoverable dispatch with no extra system | Every step costs fenced commits: about 9.5–14% throughput vs the non-durable original (measured) |
| **Fencing via `SELECT … FOR UPDATE` on (owner, token)** | A stale worker can never commit after a takeover; works with plain SQL | Writes serialize per run |
| **Reserve → reconcile budgets** | A call starts only if its worst case fits; covers retries, fallbacks and parallel branches | Worst-case reservations can refuse calls that would have fit |
| **Receipts with classes (transactional / key / lookup / none)** | Exactly-once where the target allows it; honest human reconciliation where it doesn't | Non-idempotent tools can pause runs |
| **Thread pool per run + global semaphores** | Model and tool calls are I/O-bound; easy cancellation and bounded resources | Python threads can't be killed; abandoned calls finish in the background |
| **Declarative router conditions (JSON DSL)** | No `eval`, validated at save and run time, shared test vectors | Less expressive than code |
| **UCB1 (c = 0.5) per route key by default; policies pluggable; reward per step from reference evals** | Simple, deterministic exploration, explains itself in traces; c = 0.5 beat 1.0 in simulation and replay | UCB1 is slow to react after long stable periods. Sliding-window UCB is available for shifting workloads (measured trade-off in routing.md) |
| **Local inference via Ollama** | Free, reproducible evaluation on a laptop | Small models; one generation at a time on one GPU |
| **ClickHouse for history, Postgres fallback** | Analytics-friendly storage; the free tier still works | The Postgres fallback costs about 21% throughput (measured) |
| **Ownership on workflows; 404 for foreign ids** | One authorization chain covers every child resource | Legacy rows need a manual claim |

## Status: what is implemented, validated, simulated, future or unsupported

| Capability | Implemented | Validated by | Notes |
|---|---|---|---|
| Durable queue, leases, fencing, checkpoints, outbox | yes | 19 integration tests (each failure point); SIGKILL benchmarks; container end-to-end | at-least-once + dedup, **not** exactly-once execution |
| Idempotent tools + reconciliation | yes | 11 integration tests (crash inside/after the effect), mutation-checked | demo targets are local tables |
| Budget governance | yes | 23 + 8 tests incl. a 50-thread reservation race | provider bills are estimates (price table) |
| Parallel DAG, back-pressure, cancellation | yes | 13 scheduler tests, 8 back-pressure tests, admission benchmark (0 over-admitted) | |
| Conditional routing | yes | 10 router tests + 37 shared vectors + diff test | |
| Dynamic tool-calling agents | yes | 8 engine tests (allowlist, limits, invalid args, structured fallback, crash recovery); real-model probe on 3 local models ([agents.md](agents.md)) | small local models over-call tools; see probe |
| In-flight call cancellation | yes | 9 tests incl. 3 mutation-checked; real Ollama stop measured (9 reps, [cancellation.md](cancellation.md)) | only Ollama and mock providers register aborters; side effects are not interrupted, by design |
| Security / multi-tenancy | yes | Security, session and trace tests: IDOR probes, a route-authorization inventory, refresh rotation with an 8-way race, CSRF, revocation (REST and WebSocket), admin role, limiter failure policy, trace allowlist, log scrubbing ([security.md](security.md)) | **not independently audited**; strict CSP since Phase 27; no MFA |
| Live execution view (reliable delivery, explanations, summary) | yes | Phase 22: 8 WebSocket contract tests (reset, pause/resume, offsets; mutation-checked), 29 web unit tests (stream client, trace model, feed, canvas; mutation-checked); local-stack e2e (drop → resume, recreated list, reconciliation pause → resume, parallel run); scale audit at 20k/100k events ([live-tracing.md](live-tracing.md)) | live list stays best-effort; gaps are reported and backfilled from the trace store; browser layout/paint not measured |
| Connectors, provider plugins, inbound webhooks | yes | Phase 25: versioned connector/provider contracts; typed integration errors; per-connection timeout, retry, auth and account scope; deadline-guarded lookups (A-TL-7); HMAC webhooks with one run per event; three example connectors against local mock systems; OpenAI-compatible provider plugin tested against local Ollama ([integrations.md](integrations.md)) | mock targets only (no commercial product integrations); plugins are trusted code |
| Sustained load and saturation experiments | yes | Phase 24: open-loop arrivals through the real API on an isolated native Postgres; saturation sweeps, 10 min sustained, worker kills + duplicate delivery + cancellation + provider stall under load, admission backpressure, parallel fan-out ([scalability.md](scalability.md)) | one laptop, mock inference, minutes not days; not production capacity |
| Browser end-to-end tests | yes | Phase 23: 13 Playwright tests through the real web/API/worker on an isolated stack; recovery via a real process death; repeated 5× for timing-sensitive specs. Phase 36: 26 tests, including axe (WCAG 2.1 A/AA) on 7 pages, a 390 px phone check and reduced motion; opt-in real-model, performance and screenshot specs ([e2e.md](e2e.md)) | Chrome/Chromium only; CI job written, not yet run on GitHub |
| Frontend performance | measured | Phase 36: load timings, bundle sizes and frame times from the production build ([performance.md](performance.md)) | localhost, no throttling: best case |
| Observability (metrics, batched traces, ops page) | yes | tests + container end-to-end | no alerting rules shipped |
| Adaptive routing on real models | yes | Phase 18: production policies in simulation (50 seeds), offline replay (30 orderings) and an online experiment with real inference ([routing.md](routing.md)) | small task set; one machine; few online seeds |
| Agent-quality evaluation | measured | Phase 19: 63-task suite through the real engine on 3 local models, split-guarded (tuning/dev/held-out/adversarial), bootstrap intervals, hand review of unauthorized-tool answers; judge validity checked against constructed degradations ([eval-suite.md](eval-suite.md)) | synthetic tasks, one annotator; small models falsely claimed unauthorized actions in 5 of 36 runs (engine blocked the actions) |
| Infra scaling numbers | measured | `infra_bench.py`, 3 repetitions, one laptop | mock latency; **not** production capacity |
| Original "−50% cost" routing benchmark | **simulated** | `routing_benchmark.py` | modeled outcomes; kept for history only |
| CI on GitHub | written | executed locally via `scripts/ci_local.sh` | **not yet run on GitHub** |
| Public deployment | **future** | — | needs managed services and secrets ([release-readiness.md](release-readiness.md)) |
| Real customer or production usage | **none** | — | no claims made |
| Exactly-once external side effects for non-idempotent targets | **unsupported by design** | — | the system pauses for a human instead |
