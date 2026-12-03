# Overnight handoff (Phases 53–68), 2026-12-03

Branch `enhancement-iii`, all commits local. Nothing was pushed, merged,
deployed, provisioned or bought. **Implementation is frozen**: no further
feature phases. The tracker with the lock log is
[PROGRESS-OVERNIGHT.md](PROGRESS-OVERNIGHT.md); the test evidence is
[VERIFICATION-OVERNIGHT.md](VERIFICATION-OVERNIGHT.md).

## 1. Completed phases

| Phase | Commit(s) |
|---|---|
| 53 Independent audit ([OVERNIGHT_AUDIT.md](../audit/OVERNIGHT_AUDIT.md)) | in the later commits |
| 54 Multimodal reliability | c532ff2 |
| 55 Artifact security and lifecycle | 318b7f2 |
| 56 BYOK security and provider correctness | 9d20595 |
| 57 Quotas and billing boundaries | 42c2f7d |
| 58 Resource-aware scheduling | f0e9af8 |
| 59 ClickHouse stability and trace durability | 5ac754a, eeeda14 |
| 60 Cloud deployment profile; 61 public-access controls | 741a93f |
| 62 Multimodal and BYOK UI | 83407cd |
| 63 Dependency security and build compatibility | 77c2b8f |
| 64 Frontend performance and test isolation | 887c479, cf0b6ad |
| 65 Final verification | a9ede7e, 61c8763 |
| 66 Upgrade runbook for the existing site | a5f8ab9 |
| 67 Repository presentation | 0b07e34 |
| 68 Handoff and freeze | this commit |

## 2. Code changes (summary)

- **Trace durability.**
  - Failed ClickHouse batches spill to Postgres (migration
    `0024_trace_event_spill`) and drain back later.
  - A circuit breaker keeps runs fast during an outage; the worker
    reconnects lazily; reads are merged and de-duplicated.
  - Optional retention (`TRACE_RETENTION_DAYS`).
- **Media.**
  - Pixel cap on OCR renders and memory-limited processor subprocesses.
  - Page and timeout clamps in the worker.
  - Atomic previews; expired artifacts can no longer be read or searched.
  - Retention runs every 15 minutes, not only at start-up.
- **Uploaded content.** It is fenced as untrusted data for agents. Tools with
  side effects are refused on it unless a workflow opts in.
- **BYOK.**
  - AAD v2 binds the endpoint.
  - Calls are cancellable with a deadline.
  - The spend limit is enforced even with quotas off.
  - Provider request shapes fixed (OpenAI reasoning models, JSON mode,
    Gemini thinking tokens, Anthropic empty blocks).
  - Google keys are redacted.
- **Quotas.**
  - Usage rows are classified by who pays.
  - MP3 and Ogg durations are measured.
  - Failed processing is charged; the judge and embeddings are charged.
  - The storage check holds a lock.
  - A safety check refuses platform-paid inference on the free tier.
- **Scheduling.** Ollama `num_ctx` and `keep_alive`, an output-token cap, and
  a free-memory gate before accepting runs.
- **Cloud and public access.**
  - `docker-compose.cloud.yml` (only Caddy exposed), Caddyfile, env template,
    `check_env`, model install, backup and restore scripts.
  - Invite-only sign-up with `MAX_USERS`.
  - `COOKIE_PATH` for the same-origin `/api` rewrite.
  - Purge of long-expired sessions.
- **Web.**
  - Confirmations before destructive actions, accessibility fixes, and an
    uploaded-content provenance note.
  - File list paging; previously stopped silently at 100.
  - Lazy thumbnails.
  - CSP fixes: a relative API base, the WebSocket and upload origins,
    `blob:` audio.
  - Vite 7, Vitest 4, Playwright 1.65.
  - Explicit e2e category scripts; the `E2E_REAL_MODEL` conflict fixed.

## 3. Security defects found and fixed

| Id | Severity | Defect | Status |
|---|---|---|---|
| M-1 | High | A crafted PDF could make OCR render a ~40k×40k image (several GB) in an unlimited child process | Fixed (pixel cap and RLIMIT_AS) |
| M-2 | Medium | Transcripts, vision output and retrieved text reached agent prompts unfenced; injected text could steer side-effect tools | Fixed |
| B-1 | Medium | A stored key's endpoint was not bound by its encryption, so a database writer could repoint a key to their host | Fixed (AAD v2; old openai_compatible keys must be re-saved) |
| B-2 | Medium | Cancelled or timed-out BYOK calls kept running, and the retry sent a second billed request | Fixed |
| B-3 | Medium | The per-key spend limit was skipped when quotas were off | Fixed |
| B-7 | Medium | Wrong request shapes for OpenAI reasoning models | Fixed |
| Q-2, Q-3 | Medium | Unmeasured MP3/Ogg duration (no audio cap); failed processing and the judge were free CPU | Fixed |
| Q-4 | Medium | Expired artifacts stayed readable; retention ran only at start-up | Fixed |
| T-1 | Medium | ClickHouse outages lost trace history | Fixed |
| (Phase 63) | Medium | CSP broke the same-origin deployment build and blocked audio previews | Fixed |
| (Phase 64) | Low | Files page silently hid files beyond the first 100 | Fixed |
| (Phase 65) | Low | A scrollable region was not keyboard-reachable (WCAG) | Fixed |

Plus B-4..B-10, Q-5..Q-12 and M-5..M-8 (low or info), all fixed. Open: M-4
(a vision retry after a timed-out render charges pages twice; low). M-3, B-11,
B-12 and Q-13 are accepted and documented.

## 4. Multimodal reliability

- The reliability matrix is in the audit (Phase 54).
- A document node whose model answer is not JSON now reports a model failure
  instead of "fields missing".
- Capability probes are bound to model digests.
- Cache keys include the OCR engine, render size and whisper model.
- Tonight's processor smoke test: OCR WER 0.000 (110 ms), whisper WER 0.000
  (496 ms).
- Earlier evaluation, reused (synthetic data): CER 0.0028, WER 0.02,
  retrieval 1.0, vision 5/6, invoices 24/24.

## 5. BYOK validation

- Unit and integration tests run against local emulators: sealing, AAD v2
  and legacy opening, owner re-check, cancellation and deadline, request
  shapes, redaction, spend limits.
- **No real external provider was called** (no paid APIs). Real provider
  connectivity is unverified.

## 6. Free-tier quota validation

- Reservations, charging classes, refused-call settlement and storage
  concurrency are tested (a concurrent upload test with real committed
  sessions).
- The free-tier safety check is covered by a test.
- Not exercised on a public host.

## 7. ClickHouse investigation (A-P38-11)

- **Explained:** global out-of-memory kills inside the 2.9 GB, swap-less
  shared Docker VM. ClickHouse was killed at 238 MB, well under its own
  1 GiB cap. The trigger workload is not identified.
- No ClickHouse restart happened during the overnight session: the last
  start was 05:29 UTC, before the 08:39 UTC start.
- See [clickhouse-stability.md](../clickhouse-stability.md).

## 8. Resource scheduling changes

`OLLAMA_NUM_CTX`, `OLLAMA_KEEP_ALIVE`, `MAX_OUTPUT_TOKENS` and
`MIN_AVAILABLE_MEMORY_MB` are all off by default locally and set in the
cloud profile. See [scheduling.md](../scheduling.md).

## 9. Deployment architecture

- The existing Vercel project serves the web app and rewrites `/api` to one
  Oracle Always Free A1 VM.
- The VM runs everything else behind Caddy, ClickHouse included.
- WebSockets go directly to the VM.
- See [cloud.md](../deployment/cloud.md) and
  [upgrade-runbook.md](../deployment/upgrade-runbook.md).

## 10. Expected hosting cost

- **$0 a month**, or about $1 a month if a domain is bought.
- Without Oracle A1 capacity, the full architecture does not fit under $10 a
  month. The cheapest option found (Hetzner CAX21) costs about €12.69 with
  VAT.

## 11. ARM64

- Every image in the profile publishes `linux/arm64` (checked).
- The API and worker built for arm64 on this laptop's Linux VM in Phase 52.
- **Not run on Ampere hardware;** CPU-only latency there is unknown.

## 12. Test results

- API: 428 passed.
- Worker: 586 passed, 6 skipped.
- Web unit: 90 passed. Type checks clean; production build OK.
- Browser mock suite: 38 passed, 6 skipped.
- Accessibility: 0 violations in 34 page and viewport combinations.
- Dependency audits: 0 vulnerabilities in all four scopes.
- Secret scan: 0 real findings.
- All three compose configurations render.
- Real inference smoke test: qwen2.5:0.5b run and replay completed.

## 13. Skipped tests and reasons

- **Worker:** 5 opt-in live-model tests. The processor memory-limit test is
  skipped because it is Linux-only.
- **Browser:** journey and real-model ×2 (opt-in real models), real-multimodal
  (3.2 GB vision model on a machine whose swap was nearly full), perf
  (machine not quiet), and the release screenshot set.
- Details: [VERIFICATION-OVERNIGHT.md](VERIFICATION-OVERNIGHT.md).

## 14. Remaining items, classified

| Class | Item |
|---|---|
| **Release blocking** | Third-party design references (`docs/design-references/21–24`) and concept mockups (`25–27`) sit in unpushed commit `42a1268` of this public repository. Decide before pushing ([third-party-assets.md](../release/third-party-assets.md)). |
| **Release blocking** | The licence for the demo speech files (macOS system voices) has not been reviewed. |
| Nonblocking | M-4 (double page charge on a timed-out vision retry) |
| Nonblocking | Images install from version ranges (no lock) and use base-image tags, not digests; whisper.cpp is pinned by tag, not commit |
| Nonblocking | `window.confirm` dialogs; the Fable refinement list ([phase62-ui-integration.md](../design-review/phase62-ui-integration.md)) |
| Deferred (shared resources) | Docker image rebuilds and image-level audit; live ClickHouse kill test; real-multimodal and journey browser specs; browser load timings; the processor memory limit on Linux |
| Deployment prerequisite | Oracle A1 capacity; an API host name; Vercel, Render and Neon dashboard access; owner approval to push and deploy |
| External validation | Vercel rewrite behaviour (`Set-Cookie`, body size, 120 s timeout); ARM64 hardware performance; real BYOK providers; an independent security test |
| Already broken in production | The live site's Upstash Redis host no longer resolves, so live streaming on today's site does not work |

## 15. Local commit identifiers

`5ac754a 318b7f2 9d20595 42c2f7d c532ff2 f0e9af8 eeeda14 741a93f 83407cd 77c2b8f 887c479 cf0b6ad a9ede7e 61c8763 a5f8ab9 0b07e34`
and the handoff commit.

## 16. Exact next steps

1. Decide on the design references (keep `42a1268` local, remove the files,
   or rewrite the unpushed commit), then review this branch.
2. Check the licence for the demo voices, or regenerate the clips.
3. On a quiet machine:
   - `npm run e2e:real-text`, `npm run e2e:real-multimodal` and
     `npm run e2e:perf` (under the `heavy` lock if others are working);
   - worker `STAGEHAND_LIVE_VISION=1 pytest`.
4. Follow [upgrade-runbook.md](../deployment/upgrade-runbook.md):
   - Neon backup;
   - Oracle VM;
   - image builds and image audit;
   - data rehearsal;
   - Vercel preview checks;
   - promotion.

## 17. Fable UI refinement recommendations

- A shared styled `ConfirmDialog`.
- Files page: sort, search and bulk actions.
- The builder's run-files dialog: previews.
- Media output views: page thumbnails beside evidence, seekable transcript
  audio.
- The providers capability table on narrow screens.

See [phase62-ui-integration.md](../design-review/phase62-ui-integration.md).

## 18. Stagehand service status (04:50 local)

- The dev stack was restarted on tonight's code with `scripts/dev_stack.sh`.
  It had been running code from 01:18.
  - API :8010, workers ×2, web :5173.
  - Health: db, redis and clickhouse all ok.
- Containers:
  - `stagehand-postgres` and `stagehand-redis`: up 45 h, 0 restarts.
  - `stagehand-clickhouse`: up 4 h, no restart tonight.
- The dev database is at migration `0024`.
- **Data added for testing:** one account (`a11y-sweep-20261203@example.com`)
  with one workflow, two runs and two files. Its password is in this
  session's scratchpad only.
- **Housekeeping now active on the dev API:** sessions that expired more than
  7 days ago are purged every 15 minutes. Their refresh tokens go with them.
  These sessions can no longer sign anyone in.
- Ollama 0.40.18: no model loaded.

## 19. Machine resources, initial versus final

| | Initial (03:39) | Final (04:49) |
|---|---|---|
| Memory free (`memory_pressure`) | 32% | 41% |
| Swap | 18.6 of 19.5 GB | 18.8 of 20.5 GB (already full before the session) |
| Load (1/5/15 min) | 4.1 / 4.6 / 3.7 | 2.9 / 3.1 / 3.7 |
| Disk free | 88 GiB | 87 GiB |
| Colima VM available | 0.92 GB | 0.90 GB |
| Ollama models loaded | none | none |
| Shared locks held or queued | none | none |

## 20. Impact on Onboard.dev and Veylattice

- **Veylattice:** all 12 running containers were up 45 h before and after.
  The 13th is a one-shot migrate job that exited 10 days ago. Nothing was
  restarted.
- **Onboard.dev:** `onboard-api-1` (and its web and worker) exited cleanly at
  06:25 UTC, before this session started. `onboard-postgres-1` and
  `onboard-redis-1` exited cleanly (code 0, not out-of-memory) at 08:57:28
  UTC, during this session. I checked my own command history for that
  window: no Docker stop, compose down, kill or restart, only read-only
  `docker inspect`, `exec` into Stagehand's ClickHouse and `dmesg`. At that
  moment I was editing `worker/quotas.py`, so the stop was not caused by this
  session; its own session most likely stopped them.
- **This session did not:**
  - stop, restart or modify any unrelated service, container, image,
    volume, database or repository;
  - change any global Docker, Colima or Ollama setting;
  - unload any model.
- Heavy work (builds, suites, browser runs, inference) ran one at a time
  under the shared lock. Each run found the lock free (0 s wait) and
  released it.
