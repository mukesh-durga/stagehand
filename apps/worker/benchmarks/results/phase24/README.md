# Phase 24 results

Produced by `benchmarks/soak.py` on 2026-12-02 (Apple M3 Pro). Analysis and
caveats: [docs/scalability.md](../../../../../docs/scalability.md).

`<experiment>.json` is the summary; `<experiment>.timeline.jsonl.gz` is the 1 Hz
sample stream.

Code version per file (two changes were made during the phase):

| Files | Admission | Live-list TTL |
|---|---|---|
| `saturation_low`, `saturation_high_16clients`, `saturation_api1`, `saturation_api2`, `saturation_api2_slots8`, `ab/before_*` | three count statements | 24 h |
| `saturation_api2_slots8_onecount`, `ab/after_*`, `saturation_mixed`, `sustained` | one count statement | 24 h |
| `faults`, `backpressure` | one count statement | 15 min |
| `parallel` | one count statement | 60 s (`LIVE_EVENTS_TTL_SECONDS=60`, to verify expiry) |

`saturation_high_16clients` used 16 client threads; all others use 64.
