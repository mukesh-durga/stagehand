# Benchmark limitations

Every number this release reports was measured on **one laptop**: an Apple M3
Pro, 18 GB. The dependencies ran locally (native Postgres or a container;
Redis and ClickHouse in a shared Colima VM). This page lists what those
numbers can and cannot support.

## Applies to everything

- **Not production capacity.** There was no network between API, Postgres,
  Redis and workers. Postgres was untuned. Other projects shared the machine.
  No figure here predicts behaviour on other hardware or at another scale.
- **No real users or customer data.** All workloads are synthetic.
- **No commercial model provider was called.** There are no API costs and no
  provider rate limits. "Cost" figures in mock runs come from the price table,
  not from invoices.
- **Repetitions are few.** Most infrastructure figures are medians of 3–9
  runs, and variance between sessions was visible (see the Phase 21 notes in
  [performance.md](../performance.md)). Treat differences under about 5% as
  noise.

## By benchmark

| Benchmark | What it supports | What it does not |
|---|---|---|
| Crash recovery ([experiments.md](../experiments.md)) | With SIGKILLed workers, every run completed and no supported side effect was duplicated (120/120, 0 duplicates) | Exactly-once for arbitrary external systems (only transactional or idempotency-keyed tools are covered). Stalled heartbeats, network partitions and Postgres failover are covered by tests, not measured |
| Durability overhead ([performance.md](../performance.md)) | The durable worker's throughput cost against the non-durable worker under mock latency: Program I 9.5% / 14%; Phase 21 8.9% / 6.4% | Overhead with real model latency, where it is proportionally much smaller (steps last seconds) |
| Branch parallelism | 3.3× for 4 independent branches with mock latency | Speedup with local Ollama, which serializes generation on one GPU |
| Sustained load and saturation ([scalability.md](../scalability.md)) | Knees and bottlenecks on this machine, and the absence of leaks over 10 minutes | Behaviour over days. Multi-host scaling. Redis restarts or Postgres failover under load (not run, to avoid touching shared infrastructure). The soak used a native Postgres 14 cluster instead of the compose Postgres 16 |
| Admission control | No over-admission at capacity (20 of 80 admitted, 60 × 429) | Fairness between tenants beyond the per-user cap |
| Adaptive routing ([routing.md](../routing.md)) | On 82 held-out synthetic tasks with two local Qwen models: frozen-greedy UCB1 kept 96.3% of the 3B quality at −20.5% latency, and the production (exploring) policy 95.0% at −26%. Online over 80 steps, learning did **not** beat always-strong | Online routing, which sees only the chosen model's outcome (the online check was small). Commercial models. Any dollar savings. Category-level claims (5–22 tasks per category) |
| Agent / eval suite ([eval-suite.md](../eval-suite.md)) | How these local models behave on these synthetic tasks, scored with leakage guards | Real-user effectiveness. Out-of-distribution performance (held-out tasks share templates with dev). Labels came from one non-blind annotator |
| LLM judge | Agreement and consistency of a local judge on this dataset | Judge validity for other domains or models |
| Live tracing / E2E (Phases 22–23) | Correctness of delivery, resume and dedup in the browser on one machine | Behaviour across real networks, proxies or mobile clients |
| Integration demo (Phase 25) | The connector contract, egress rules, signed webhooks and the deadline-guarded lookup, against local **mock** systems with injected faults | Any real helpdesk, document store or SaaS product |

## Simulated results kept for history

The Milestone 15 adaptive-routing benchmark used fixed quality and latency
distributions and never called a model. It is labelled **SIMULATED** in
[experiments.md](../experiments.md). It was superseded by the real-inference
evaluation and is not cited as evidence.

## Reproducing

Each benchmark has a command in its doc. These were re-run for this release:

- the infrastructure smoke (`benchmarks/infra_bench.py smoke`, in
  `scripts/ci_local.sh`);
- the soak harness unit tests.

The full experiments take from minutes to hours and were not re-run.
Their result files are committed with the date and environment they were
measured in.
