# Overnight hardening (Phases 53–68): tracker and handoff

**Resume point after compaction: read this file first.**

- Branch: `enhancement-iii`. The starting HEAD was `e05629c`.
- All commits stay local: no push, merge or deploy.
- Phases 53–68 are authorized consecutively, in the owner's overnight brief of 2026-12-03.

## Shared-machine protocol (Stagehand, Onboard.dev and Veylattice have equal priority)

- Lock directory: `/tmp/ai-dev-resource-locks/` (`PROTOCOL.md`, `lockctl.py`).
  - Stagehand created it at 03:40 local; no protocol existed before.
  - The protocol was self-tested: first-in-first-out ordering, owner-only release, takeover after the owner's process dies.
  - Onboard.dev confirmed it uses protocol v1 unchanged. Its plan is a few short Docker test targets, with no inference or browser suites.
  - Veylattice was informed.
- Heavy work always runs as `/usr/bin/python3 /tmp/ai-dev-resource-locks/lockctl.py run heavy stagehand "<op>" -- <cmd>`.
  - Heavy work covers Docker builds, Playwright suites, real inference, and the large API/worker pytest runs.
  - Limits: one bounded batch per acquisition, Playwright workers = 1, inference concurrency 1.
- Never touch: Onboard.dev (`~/Desktop/Onboard.dev`, node :3200/:3300, `onboard-*` images), Veylattice (`veylattice-*` containers, ports 3001/5433/5434/8443/8890, preview stacks :8179/:8200/:8300), Colima, Docker, or the shared Ollama configuration.

## Initial machine state (2026-12-03 03:39 local, 08:39 UTC)

| Item | Value |
|---|---|
| Host | M3 Pro, 18 GB. The memory_pressure tool reported "free 32%". Swap: **18.6 of 19.5 GB used** (heavy, pre-existing). Load 4.1 / 4.6 / 3.7 |
| Disk | 88 GiB free on the data volume (79% used) |
| Colima VM | 2.9 GB, no swap. Inside the VM: 1.98 GB used, 0.92 GB available |
| Containers | stagehand-{postgres, redis} up 43 h; stagehand-clickhouse up 3 h (16 restarts); 13 veylattice-* containers healthy |
| Ollama | 0.40.18 shared, **no model loaded** |
| Stagehand dev stack | API :8010, workers ×2, web :5173: all health checks ok |
| Other sessions | onboard-dev-36 (busy), veylattice-e8 (idle) |

## ClickHouse incident evidence, recorded early (Phase 59)

- `docker inspect stagehand-clickhouse`: `OOMKilled=true`, `RestartCount=16`, last finished 05:29:36Z.
  - The A-P38-11 record said `OOMKilled=false` at 00:17Z.
- VM kernel log (`colima ssh -- sudo dmesg -T`, read-only): four **global** OOM kills, all inside the shared 2.9 GB VM, which has no swap:
  - `stagehand-clickhouse`, twice;
  - two backends of `stagehand-postgres`.
  - Timestamps are 00:27 VM-local; the VM clock drifts about 2 min.
- Postgres logged "not properly shut down; automatic recovery" at 05:29:39Z, and recovered on its own.
- ClickHouse "unclean restart" starts: 00:17, 02:31, 02:52, 05:00, 05:29 (twice) UTC. A crash loop of 11 starts at 20:48–20:50 UTC on 2026-12-02.
- Earlier OOM kills are no longer in the kernel ring buffer. The workload that drove VM memory up is not identified.

## Phase status

| Phase | Status | Commit |
|---|---|---|
| 53 audit | findings in docs/audit/OVERNIGHT_AUDIT.md (T, B, Q, M ids) | |
| 54 reliability | done (M-2, M-5, M-6 and matrix) | c532ff2 |
| 55 artifacts | done | 318b7f2 |
| 56 BYOK | done (B-1..B-10, Q-10) | 9d20595 |
| 57 quotas | done | 42c2f7d |
| 58 scheduling | done (num_ctx, keep_alive, output cap, memory gate) | f0e9af8 |
| 59 ClickHouse | done: 59a spill (5ac754a); retention and incident doc | eeeda14 |
| 60 deploy profile | done: docker-compose.cloud.yml, Caddy, .env.cloud.example, scripts/cloud/*, docs/deployment/cloud.md. Not deployed; no builds run | 741a93f |
| 61 public security | done: SIGNUP_MODE/invite/MAX_USERS, COOKIE_PATH, session purge, wsBase, VITE_UPLOAD_BASE_URL, security.md section | 741a93f |
| 62 UI integration | done: confirmations, a11y fixes, uploaded-content provenance; refinement list in docs/design-review/phase62-ui-integration.md. Browser suite not yet run (Phase 64) | 83407cd |
| 63 dependencies | done: pip-audit clean (API, worker), npm prod 0; dev 8→0 (vite 7.3.8, vitest 4.1.12, playwright 1.65.2); CSP fixes (relative /api base, blob: media); container rebuild deferred with commands | 77c2b8f |
| 64 perf/test isolation | done (887c479 + follow-up): Files paging defect fixed; explicit e2e category scripts; vite-node pinned; E2E_REAL_MODEL conflict fixed (analysis.spec judge-aware); isolation re-checked (stagehand_e2e, Redis DB 13 on stagehand-redis, ports 8012/5174); lazy thumbnails; bundle re-measured. Browser: 7 passed, 1 skipped (real-multimodal, opt-in); analysis with E2E_REAL_MODEL 1 passed | see git log |
| 65 final verification | done: docs/upgrade/VERIFICATION-OVERNIGHT.md (API 428, worker 586+6 skipped, web 90, browser 38+6 skipped, a11y 0/34 after fix, smoke inference) | a9ede7e |
| 66 upgrade preparation | done: docs/deployment/upgrade-runbook.md (live inventory read-only: pre-CSP build, Render hosted demo, 27 s cold start, Upstash Redis host gone) | a5f8ab9 |
| 67 repository presentation | done (0b07e34): README screenshots, run-it table, security boundaries, labelled multimodal results, current limitations; docs/release/third-party-assets.md (4 third-party references + 3 concept mockups: exclude; commit 42a1268 not pushed) | 0b07e34 |
| 68 handoff and freeze | done: docs/upgrade/HANDOFF-OVERNIGHT.md. **Implementation frozen.** Resume point: none; next steps are owner decisions (handoff §16) | see git log |

## Lock activity log

| Time (local; "~" = reconstructed from the run order, ±3 min) | Operation | Waited | Held |
|---|---|---|---|
| 04:27 | `vite build` after the Vite 7 upgrade (Phase 63); memory 36% free before | 0 s (lock free) | ~3 s |
| 04:28 | `vite build` with the same-origin settings, to a scratch outDir (Phase 63) | 0 s | ~3 s |
| 04:30 | Playwright multimodal + analysis + security, workers=1 (Phase 64); 39% memory free | 0 s | ~40 s |
| 04:31 | Playwright analysis with E2E_REAL_MODEL (mock workers, no inference) | 0 s | ~20 s |
| 04:32 | trace-scale render benchmark (load average 8 at start: noisy) | 0 s | ~40 s |
| 04:35 | Playwright Files tests incl. new paging test; 47% memory free | 0 s | ~25 s |
| ~04:30 | API pytest full suite | 0 s | ~30 s |
| ~04:31 | worker pytest full suite; 34% free | 0 s | ~80 s |
| ~04:33 | web production build | 0 s | ~3 s |
| ~04:33 | Playwright full mock suite, workers=1 (background) | 0 s | ~2.5 min |
| ~04:40 | real-inference smoke qwen2.5:0.5b, run + replay; 41% free | 0 s | ~5 s |
| ~04:41 | axe sweep 34 pages/widths; re-run after fix | 0 s | ~2 min each |
| ~04:43 | media processor smoke (Tesseract, whisper.cpp); 45% free | 0 s | ~2 s |
| ~04:44 | Playwright multimodal spec with screenshots | 0 s | ~25 s |

## Notes per phase

### Fix plan (from the audit; check off by commit)
- Phase 55 (artifacts): M-1 OCR pixel cap and child RLIMIT_AS, Q-9, Q-4 periodic retention and worker expires_at, Q-5 needs_reconciliation, Q-8 atomic preview, M-7 worker clamps, M-8 search status join.
- Phase 56 (BYOK): B-1 base_url in AAD, B-2 cancel/deadline for BYOK HTTP, B-3 spend limit always on plus Gemini thoughts, B-4 per-attempt revocation, B-5 per-candidate fallback, B-6 localhost. names, B-7 OpenAI reasoning params, B-8, B-9 scrub-then-truncate plus AIza pattern, B-10.
- Phase 57 (quotas): Q-1 worker charge_class, Q-2 audio duration bound and charging on failure, Q-3 judge quota, Q-10 refused call settles 0, Q-11 embedding metering, M-3 recovery double charge, M-4.
- Phase 54 (reliability): M-2 fence media-derived input, M-5 cache/probe keys, M-6 unparseable vs absent.

### Phase 60/61 decisions (recorded before compaction)
- Oracle official page (read 2026-12-03): A1 = 2 OCPU / 12 GB (1,500 OCPU-h, 9,000 GB-h per month), 200 GB block storage; idle instances are reclaimed if over 7 days p95 CPU < 20%, network < 20% and memory < 20%.
- Vercel external rewrites: WebSocket, body-size limit and Set-Cookie forwarding are NOT stated in the docs. CDN origin timeout is 120 s (changelog). These must be verified on a preview deployment.
- Auth design: the access token travels in the Authorization header (memory/localStorage); only /auth/refresh and /auth/logout use the HttpOnly refresh cookie (SameSite=Lax, path /auth). On *.vercel.app (a public suffix), a separate API host is cross-site, so the Lax cookie is not sent.
  - Plan: a Vercel rewrite /api/(.*) -> https://API_HOST/$1, making /api same-origin. Make the cookie path configurable (COOKIE_PATH=/api/auth).
  - WebSocket goes direct to wss://API_HOST (token in the subprotocol, no cookie).
  - Optional VITE_UPLOAD_BASE_URL sends uploads direct with the bearer token, if the rewrite refuses bodies of 10 MB.
- Running dev stagehand-postgres and redis are still published on 0.0.0.0 (containers created before the 127.0.0.1 compose change). Recommend recreating them; not done tonight.
- The free-tier profile from Phase 52 disabled ClickHouse; the new cloud profile (docker-compose.cloud.yml) keeps it, as tonight's brief requires.
