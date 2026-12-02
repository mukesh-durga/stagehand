# Phase 28 benchmark results

Produced by `benchmarks/soak.py` on an isolated native Postgres 14 cluster and
an API on a separate port; see `docs/scalability.md` ("Phase 28").

The directories below were run alternately (off, on, off, on), so that drift
on the host affects both settings.

| Directory | Experiment | Setting |
|---|---|---|
| `gate_off_{1,2}` | `saturation`, 120/160/200 runs/s, 8 slots | `MAX_CONCURRENT_REQUESTS=1000`: the gate is effectively off, being far above the DB pool. `RUN_LANES_ENABLED=false`. |
| `gate_on_{1,2}` | same | `MAX_CONCURRENT_REQUESTS=0`: the default, sized to the DB pool. `RUN_LANES_ENABLED=false`. |
| `lanes_off_{1,2}` | `saturation_mixed`, 25/35/45 runs/s, 40 s steps | `RUN_LANES_ENABLED=false` (single FIFO) |
| `lanes_on_{1,2}` | same | lanes with **weighted round-robin 3:1**. This was the first design; it was measured as harmful and replaced. |
| `lanes_v2_off_{1,2}` | same | `RUN_LANES_ENABLED=false` |
| `lanes_v2_on_{1,2}` | same | lanes with **short-first, aging (10 s) and a long-slot cap (1 per worker)**. This is the shipped design. |

Each directory holds `<experiment>.json` (the summary) and
`<experiment>.timeline.jsonl` (per-second samples).
