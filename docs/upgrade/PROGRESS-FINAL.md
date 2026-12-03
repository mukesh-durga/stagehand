# Final debugging, real AI validation and release verification

Started 2026-12-02 from `enhancement-iii` @ 6be5220. This is not a feature
program: run everything together on real local inference, fix what breaks,
and verify the release. Defects: audit A-P38-1…10. One scoped commit.

| # | Section | Status |
|---|---|---|
| 1 | Start the full system (Postgres, Redis, ClickHouse, API, workers, web, Ollama) | done: `scripts/dev_stack.sh`; API 8010 (8000 belongs to another project), web 5173 |
| 2 | Real Ollama end-to-end validation | done: 10/10 scenarios (`docs/release/REAL_INFERENCE.md`); real-model browser tests 3/3 (with the journey) |
| 3 | A-P36-1 without weakening authentication | done: client-only fix; reproduced with a row lock; control run without the fix fails |
| 4 | Visual inspection of every page, 3 sizes | done: `apps/web/scripts/inspect-ui.mjs`; defects A-P38-3, -9, -10 |
| 5 | Animation and interaction inspection | done: frame sequences of the landing animation and a live run reviewed; live trace now follows new events |
| 6 | New-developer journey (23 steps) | done: `e2e/journey.spec.ts` on a real model; defects A-P38-1, -2, -8 |
| 7 | Four demonstrations | done: A and B on Ollama, C with a real SIGKILL (to a scratch file, recording untouched); governance incl. reconciliation |
| 8 | Stability investigation | done: see below |
| 9 | Final testing | done: all pass. Counts are under "Verification" in `docs/release/RELEASE_NOTES.md` |
| 10 | Final screenshots and recordings | done: `docs/release/screenshots-final/`, `docs/release/recordings/` |
| 11 | Release verification and commit | this commit; not pushed |

## Stability findings

- **ClickHouse memory.** 354 MiB of a 2.8 GiB limit after more than three
  hours of trace ingestion, with no restart for those hours (the earlier
  restart count of 10 dates from the Phase 28 incident, A-P28-4). Then, at 00:17 UTC
  during local CI (two image builds in the 2.8 GiB Docker VM), it restarted
  uncleanly. The restart policy brought it back, with no data loss (A-P38-11,
  cause not proven). Long-run stability is not demonstrated.
- **Ollama unavailable.**
  - The agent fails in under a second, naming the URL ("ollama unreachable
    at …: Connection refused").
  - It retries twice, then tries the fallback.
  - The run error names the node. Tested against a dead port; the real
    Ollama was not stopped.
- **Cancellation cleanup.** The cancelled run's lease is released, its
  checkpoint is `cancelled`, and no Redis keys remain. Cancellation
  arrived 0.7 s after the request, during a real model call.
- **WebSocket reconnect.** A stream dropped after two events reconnects;
  every event appears once (`e2e/resilience.spec.ts`).
- **Backend interruption.** A reload while the API is unreachable keeps the
  session and recovers (A-P38-4).
- **Timestamps.** Trace timestamps are fixed width (A-P38-6).
- **Worker failures.** The only worker tracebacks in the dev logs came from
  a deliberately configured 1 ms timeout; they are now logged as warnings
  that name the node (A-P38-7).
- **Admission (A-SC-2).** Not redesigned, as instructed.
