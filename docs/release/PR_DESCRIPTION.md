# Runtime hardening and enhancement program II (release candidate)

**Base:** `main` @ 591f9d1. **Head:** `enhancement-ii`. **Commits:** 27, one
scoped commit per phase:

- Program I, Phases 1–13: 14 commits;
- Program II, Phases 14–26: 13 commits.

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

- API 317, worker 401 (+1 opt-in), web 51, browser E2E 13: all pass. Lint is
  clean.
- `scripts/ci_local.sh` passes.
- **GitHub Actions has not run on this branch.**
- A clean install from a fresh copy passes. It covers suites, services,
  health, graceful drain and crash recovery.
- The container images build and run from `.env.example`. A `docker stop`
  mid-run drains, and the run completes.
- Upgrade checks pass from `main` and from Program I.
- No secrets in the diff.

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
- **Adaptive routing on two local Qwen models:**
  - offline replay, 82 held-out synthetic tasks: the production
    (still-exploring) policy kept 95.0% of the 3B model's quality at 26%
    lower latency. The often-quoted 96.3% / −20.5% is the frozen-greedy
    reading;
  - online, over 80 real steps, no learning policy beat always-strong
    (reward 0.826 vs 0.844).

## Known limitations

- Not deployed.
- No Content-Security-Policy yet.
- Connectors are demonstrated only against local mock systems; no commercial
  integration is claimed.
- Exactly-once holds only within Postgres. External systems get "at most
  one effect" only if they honour idempotency keys or request deadlines.
- Open findings: A-SC-3 (queue class isolation) and A-FE-5 (UI status
  header).
- The ClickHouse restart mitigation (A-SC-4) is not yet shown to hold over
  a long run.

## Checklist before merge

- [ ] CI green on GitHub Actions
- [ ] Reviewer read MIGRATION.md and agrees with the sign-in reset and
      claim step
- [ ] Decision on CSP and hosting headers before any public deployment

🤖 Generated with [Claude Code](https://claude.com/claude-code)
