# Runtime hardening, enhancement programs II and III (release candidate)

**Base:** `main` @ 591f9d1. **Head:** `enhancement-iii`. **Commits:** 39, one
scoped commit per phase:

- Program I, Phases 1–13: 14 commits;
- Program II, Phases 14–26: 13 commits;
- Program III, Phases 27–37: 11 commits;
- final debugging and real-inference validation: 1 commit.

## Final debugging pass in one paragraph

The whole system was run on local Ollama models. The last commit adds no
new feature program; it fixes what that turned up:
- A-P36-1, on the client only, without weakening refresh-token reuse
  detection;
- router branches that could not be wired after being renamed;
- agents that could not be pinned to an installed model;
- a builder that was unusable on phones;
- an unreachable API that signed users out of the UI;
- local inference shown as metered spending.

Ten real-inference scenarios, two real-model browser tests and a 23-step
new-developer journey pass. Details: `docs/release/REAL_INFERENCE.md` and
audit A-P38-1…10.

## Program III in one paragraph

Program III closes the remaining security findings and fixes runtime
correctness issues found by new tests:
- Content-Security-Policy and security headers;
- DNS-pinned connector egress;
- sealed plugins;
- a burst deadlock;
- trace timestamps;
- data-dropping downgrades.

It replaces a queue policy that the benchmark showed was harmful with
short-first lanes. It then rebuilds the web app on a design system: a
landing page, a live dashboard, the builder, a run debugger that explains
decisions, a model-intelligence page and four demonstrations. It is tested
with axe accessibility checks, a phone-width check, a reduced-motion check
and measured load and frame times. Every number in the UI comes from a
result file in the repository. The online routing result is shown as
measured: adaptive routing scored **below** always-strong.

## Summary

Stagehand's execution runtime becomes durable and observable, and is
measured:

- **Durable execution:** leases with fencing tokens, step checkpoints, and
  recovery by another worker.
- **Side effects:** idempotent tools with receipts and human reconciliation.
- **Execution:** parallel DAG execution; per-run budgets; cancellation that
  reaches in-flight model calls.
- **Agents and routing:** tool-calling agents with a save-time allowlist;
  online adaptive model routing.
- **Evaluation:** leakage-guarded evaluation.
- **Sessions:** revocable sessions with rotating refresh cookies;
  admin-only platform data.
- **Live tracing:** delivery with resume and backfill; a browser end-to-end
  suite.
- **Load testing:** a sustained-load harness.
- **Integrations:** versioned connectors, provider plugins and signed inbound
  webhooks.

Every phase was followed by verification. The independent audit (Phase 14) and
the release review (Phase 26) found defects. Each one is fixed with a
reproducing test, or documented as open:
[audit](../audit/IMPLEMENTATION_AUDIT.md).

## What reviewers should look at first

Program III:

1. **`worker/lanes.py`, `worker/consumer.py`:** short-first lanes with
   aging and a long-slot cap; the held-id release in `handle()`'s `finally`.
2. **`worker/integrations/netpolicy.py`, `http.py`:** egress address rules
   and the connection pinned to the validated address.
3. **`app/core/hardening.py`:** `ConcurrencyLimitMiddleware`, the request
   gate that fixes the burst deadlock (A-P27-1), and the API security
   headers. The web app's CSP is built in `apps/web/csp.mjs` and delivered
   by `vite.config.ts` (build meta tag, preview headers) and `vercel.json`.
4. **`apps/web/src/features/runs/useRunTrace.ts`:** the history re-read
   that fixes empty traces for finished runs (A-P33-1).

Programs I and II:

1. **`worker/engine/run_store.py`, `worker/consumer.py`:** lease, fence,
   heartbeat, handoff. These carry the correctness claims, including the
   Phase 26 heartbeat fix (A-RC-1).
2. **`worker/tools/receipts.py`:** the side-effect guard, and the
   deadline-guarded lookup (A-TL-7).
3. **`app/services/run_service.py` `_admit`:** the global admission lock (a
   known ceiling, A-SC-2).
4. **`app/services/auth_service.py`, `app/api/deps.py`:** sessions, CSRF and
   roles.
5. **`app/services/webhook_service.py`:** signatures, the replay window, one
   run per event.

## Migrations

There are 9 additive revisions (0011 → 0019). Read
[MIGRATION.md](MIGRATION.md) before merging:

- everyone signs in again (0018);
- pre-ownership workflows must be claimed (0015);
- runs queued on `main` start after up to 5 minutes (0012);
- API and worker must be upgraded together.

Both upgrade paths were rehearsed against isolated databases
([evidence](evidence/)).

## Verification (local; see [release-readiness.md](../release-readiness.md))

Phase 37, on the final tree:
- **Tests:** all pass, and lint is clean.
  - API: 333.
  - Worker: 456, plus 1 opt-in.
  - Web unit: 61.
  - Browser E2E: 26, plus 3 opt-in. The browser suite includes axe
    accessibility checks on 7 pages.
- **Local CI:** `scripts/ci_local.sh` passes, including both container
  images.
- **GitHub Actions passes on this branch (8 jobs, x86-64 and native ARM64; [deployment-validation.md](deployment-validation.md)).**
- **Clean install** from a fresh copy passes. It covers the suites,
  services, health, graceful drain and crash recovery.
- **Container images** run from `.env.example`. A `docker stop` mid-run
  drains, and the run completes.
- **Upgrades** pass from `main` and from Program I.
- **Secrets:** none in the diff.

## Measured, with limits

These are from one laptop, mostly with mock inference. They are not
production capacity; see
[benchmark-limitations.md](benchmark-limitations.md).

- **Crash recovery:** 120/120 runs completed, 0 duplicate side effects, with
  workers SIGKILLed.
- **Durability cost:** 8.9% / 6.4% lower throughput (1 / 4 workers) after
  Phase 21; it was 9.5% / 14% in Program I.
- **Sustained load:**
  - 10 min at 17 runs/s: all 10,422 runs completed, p99 queue wait 45 ms;
  - under kills and duplicate deliveries: 5,125/5,125 terminal, exactly one
    ticket per side-effect run.
- **Frontend** (production build, localhost, no throttling, so best case):
  - entry JavaScript 697.8 → 283.9 kB after code splitting;
  - landing first paint 320 ms;
  - 100-node canvas panning at p95 16.7 ms per frame, no long tasks.
- **Queue lanes:** short-run p99 queue wait 25–26 s → 3–4 s past the knee,
  and throughput +17–21%; long runs' p99 rose 7–34%.
- **Adaptive routing on two local Qwen models:**
  - offline replay, 82 held-out synthetic tasks: the production
    (still-exploring) policy kept 95.0% of the 3B model's quality at 26%
    lower latency. The often-quoted 96.3% / −20.5% is the frozen-greedy
    reading;
  - online, over 80 real steps, no learning policy beat always-strong
    (reward 0.826 vs 0.844).

## Known limitations

- Not deployed; real inference on the target VM is unmeasured. No independent
  penetration test.
- Connectors are demonstrated only against local mock systems; no commercial
  integration is claimed.
- Exactly-once holds only within Postgres. External systems get "at most
  one effect" only if they honour idempotency keys or request deadlines.
- Open findings (A-P36-1 was fixed in the final debugging pass, without
  weakening reuse detection):
  - **A-SC-2:** the global admission lock caps run creation at about
    205 runs/s. It was profiled and not redesigned, because run slots bind
    about 7× earlier on every workload measured.
- The ClickHouse memory mitigation (A-SC-4, A-P28-5) is not yet shown to
  hold over a long run.
- Frontend timings were measured on localhost without throttling; phone
  networks were not measured.

## Checklist before merge

- [ ] CI green on GitHub Actions
- [ ] Reviewer read MIGRATION.md and agrees with the sign-in reset and
      claim step
- [ ] Reviewer ran `scripts/dev_stack.sh start` and
      `demos/validate_real_inference.py` against local Ollama, or read
      `docs/release/REAL_INFERENCE.md`

🤖 Generated with [Claude Code](https://claude.com/claude-code)
