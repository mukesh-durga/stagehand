# Cloud-independent deployment validation (2026-12-10)

Everything that could be checked before an Oracle VM, a Vercel preview or
any production credential exists. No paid service, no deployment, no change
to Vercel, Render, Neon or Oracle. Branch `release/multimodal-runtime`;
the code under test is `3e4b86b`, CI run
[48533861620](https://github.com/mukesh-durga/stagehand/actions/runs/48533861620)
(all 8 jobs green).

## Where it ran

| | |
|---|---|
| Runner | GitHub-hosted `ubuntu-24.04-arm`: standard Linux arm64 runners are free for public repositories ([runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), [GA changelog](https://github.blog/changelog/2025-08-07-arm64-hosted-runners-for-public-repositories-are-now-generally-available/)); the repository is public |
| Measured on the runner | kernel `aarch64`, Docker `aarch64`, 4 vCPU, 15.9 GB RAM, Docker 28.0.4, Compose v2.38.2 |
| Not emulated | Both ARM64 jobs fail unless `uname -m` is `aarch64`; service and built images report `linux/arm64` |
| What it is not | Oracle Ampere A1 hardware. The runner's CPU model and speed differ, so timings below are indicative only |
| Models | None downloaded except the 148 MB checksum-verified whisper.cpp `ggml-base` the deployment itself uses. **No Ollama inference ran on ARM64.** |

## 1. Native ARM64 results

| Check | Result | Job |
|---|---|---|
| API suite on aarch64 (Postgres, Redis, ClickHouse services) | **450 passed, 0 failed, 0 skipped** | `arm64-native` |
| Worker suite on aarch64 with Tesseract 5.3.4, whisper.cpp v1.9.5 compiled natively (`GGML_NATIVE=OFF`, as in the image) and ClickHouse | **610 passed, 0 failed, 5 skipped** | `arm64-native` |
| The 5 skips | Only the live-Ollama opt-ins (`STAGEHAND_LIVE_VISION`, `STAGEHAND_OLLAMA_MODEL`). `scripts/release/check_skips.py` fails the job on any other skip | `arm64-native` |
| Python dependencies | `pip install` from native wheels + `pip check` clean; psycopg2 2.9.13, redis 8.2.0, clickhouse_connect 1.14.0, cryptography 51.0.1 on aarch64 | `arm64-native` |
| Linux processor memory limit (RLIMIT_AS) | Test passes natively; also stops a 3 GiB child inside the worker container | both |
| API image / worker image | Built natively, `linux/arm64`, 340 MB / 394 MB; build 23 s / 78 s (worker includes whisper.cpp) | `arm64-stack` |
| Tesseract in the image | 5.5.0; OCR of the scanned demo invoice: 14 words at 94.8% mean confidence, "invoice" found, 174 ms for the page | `arm64-stack` |
| whisper.cpp in the image | 10.9 s support call transcribed with `ggml-base`, 4 threads: **WER 0.0, 7.96 s** | `arm64-stack` |
| ClickHouse, Postgres, Redis clients | Real round trips in the suites and in the stack (traces written to and read from ClickHouse) | both |
| Packaged assets | `known_tool_names()` returns 8 in the API image | `arm64-stack` |

x86-64 jobs in the same run: `api` 450 passed; `worker` 606 passed and 9
skipped (no ClickHouse, Tesseract or whisper there), with the Linux
memory-limit test PASSED; `web` 116 passed; `e2e-smoke` 14 passed;
`security` (pip-audit, npm audit) clean; `docker` both images built.

## 2. Production container validation (cloud stack rehearsal)

`scripts/release/cloud_stack_rehearsal.py` starts the documented stack
(`docker-compose.yml` + `docker-compose.cloud.yml`, profiles `app` and
`ollama`) with throwaway secrets from `scripts/release/ci_cloud_env.py`.
`check_env.sh` passes on that `.env` and refuses the template. The script
prints no secret value. Result on ARM64: **64 of 64 checks passed**
(report artifact `arm64-stack-report` of the run above).

| Area | What was checked | Result |
|---|---|---|
| Startup ordering and health | `up -d --build --wait`: postgres, redis, clickhouse, api, ollama healthy; worker and caddy running; API applied migrations in `start.sh` | pass; 41 s from cached images |
| Non-root, permissions | API and worker run as uid/gid 10001 and can write the shared artifact volume | pass |
| Internal network isolation | Only Caddy publishes ports (80, 443, 443/udp); from the host, 5432, 6379, 8123, 9000, 8000 and 11434 refuse connections | pass |
| HTTPS | Caddy TLS (internal CA for `localhost`; Let's Encrypt is not testable without DNS), HSTS, `Server` header removed, HTTP → HTTPS, `/metrics` 404, `/health/{db,redis,clickhouse}` connected | pass |
| Production guards | Containers' own settings have no fatal problem. Refused: short `JWT_SECRET_KEY` (validation), low-entropy 48-char key (guard), `BYOK_ALLOW_LOOPBACK_ENDPOINTS=true` (API and worker), `COOKIE_SECURE=false`, `MODEL_PROVIDER=mock` (worker) | pass |
| Secret injection | Values come only from `.env`; none of the seven generated secrets appears in any container log | pass |
| Free-tier limits | Sign-up without an invite code → 403; a second active run for one user → 429 | pass |
| Workload | Tool workflow API → Redis → worker → completed; 10 trace events in ClickHouse and via the API; WAV upload; BYOK credential sealed by the API and opened only by the worker | pass |
| Graceful shutdown | Worker stops on SIGTERM in 0.7 s with exit 0; at the end all seven services exit 0 | pass |
| Worker recovery | Run queued while the worker was down completes after restart; worker SIGKILL → restart → new run completes | pass |
| Redis durability | AOF on (`everysec`); after `SIGKILL` of Redis the stream still holds the queued entry (2 → 2) and the run completes | pass |
| Cloud scripts | `install_models.sh`, `backup.sh` and `restore.sh` each reach their services with their own Compose command line | pass (after the fix below) |

Not covered here: Ollama with a model loaded (inference, memory, the
`worker.ai.probe` capability probes), Oracle's firewall, and a ClickHouse
kill under real load.

## 3. Defects found and fixed

| Defect | Effect on a deployment | Fix |
|---|---|---|
| `scripts/cloud/restore.sh` (and `backup.sh`, `install_models.sh`) called Compose without `--profile app --profile ollama` | The documented restore **failed** on the cloud stack with `no such service: ollama` before restoring anything; model installation would fail the same way | `3e4b86b`: all three pass both profiles; the rehearsal checks each script's command |
| The Caddyfile's `email {$ACME_EMAIL}` is a parse error when empty, but the cloud compose defaulted `ACME_EMAIL` to empty and `check_env.sh` did not require it | Caddy (the only public entry point) would not start | `01d85d4`: Compose and `check_env.sh` require it (reproduced with `caddy validate`) |
| Rollback instructions: "`git checkout <previous commit>`, `up -d --build`" | The previous API exits at `Can't locate revision` when a migration separates the releases, so the API stays down | Runbook §G and upgrade-runbook §5: downgrade with the current image first (rehearsed) |
| Memory-limit total stated as "10.6 GiB" | Overstated in the wrong unit | 9.9 GiB (10,112 MiB) |
| `.env.cloud.example` said traces go to Postgres | Contradicted the cloud profile (ClickHouse on) | Comment corrected |

Not a product defect, but documented: Compose lets **shell** variables
override `.env`. CI's workflow-level `POSTGRES_PASSWORD=stagehand` replaced
the generated password, and the API and worker correctly refused to start.
The runbook now has a "shell clean" check before `docker compose`.

## 4. Security verification

- **Secret scan** (`scripts/release/scan_secrets.py`, the repository's own
  scanner) over the whole branch: 2,102 file versions and 123 commit
  messages. Every hit is a deliberate fake value in test files and
  examples, the same 8 rule groups as the accepted candidate (for example,
  the one private-key block is in `apps/worker/tests/test_redaction.py`).
  Each commit of this round was scanned before its push: 0 hits.
- **Independent scanner:** none is installed (gitleaks, trufflehog,
  detect-secrets checked). Gitleaks needs the owner's approval, locally or
  as a CI job; it was not downloaded in CI, because that would sidestep the
  earlier refusal.
- **Restricted assets:** none of the 15 restricted blobs (7 design
  references, 8 macOS-voice clips) is reachable from the branch; all 15 are
  on `enhancement-iii`. No `docs/design-references` path is in the branch
  history.
- **Startup safeguards:** re-verified inside the production containers
  (section 2), not only in unit tests.

## 5. Backup, restore and rollback rehearsal

Synthetic data only, on the CI runner; no production data or secret was
used.

| Step | Result |
|---|---|
| `scripts/cloud/backup.sh` | postgres.dump 82 KB, artifacts.tgz 330 KB, redis.aof.tgz 4 KB |
| ClickHouse trace export (`FORMAT Native`, runbook §E) | 30 rows, 9.9 KB |
| `down -v`, fresh `up` | The account no longer exists (401) |
| `scripts/cloud/restore.sh` + ClickHouse import | Completed. Same password signs in; the workflow run and its output are back; artifact bytes identical (sha256); 10 of 10 trace events, 30 of 30 rows; a new run completes |
| BYOK credentials | Open with the backed-up `CREDENTIAL_PRIVATE_KEY`; do **not** open with any other key. The key is not in any backup, so it must be kept in a password manager |
| Rollback to the commit before migration `0024` | Naive start fails (exit 255, `Can't locate revision`); the current image downgrades to `0023_quotas` (the guard allows it: the spill table is empty); the previous API serves the restored data; roll forward re-applies `0024` and runs complete |
| Redis | Not restored, by design: the outbox sweeper re-publishes queued runs (worker tests); AOF survival tested separately |

Still to repeat on the VM: one backup copied off the machine and restored,
since disk, network and timings differ there.

## 6. Resource requirements (2 OCPU / 12 GB / 100 GB boot volume)

Memory. *Measured* = on the ARM64 runner, idle, no model loaded;
*estimate* = not measured on ARM64.

| Component | Container limit | Measured idle | Expected working peak | Basis of the peak |
|---|---|---|---|---|
| Postgres | 768 MiB | 37 MiB | 0.2–0.4 GiB | estimate (`shared_buffers=192MB`, 60 connections) |
| Redis | 384 MiB | 4 MiB | < 0.1 GiB | configured `maxmemory 256mb`, `noeviction` |
| ClickHouse | 1.5 GiB | 172 MiB | ≤ 1 GiB | server cap in `low-memory.xml` |
| API | 640 MiB | 89 MiB | 0.15–0.3 GiB | estimate |
| Worker (OCR, PDF rendering, whisper.cpp) | 1.5 GiB | 67 MiB | 0.4–1.0 GiB while transcribing or OCR'ing | estimate; processors capped by `PROCESSOR_MEMORY_LIMIT_MB=1536` |
| Ollama, one model resident | 5 GiB | 12 MiB | up to ~3.5 GiB (qwen2.5vl:3b) | qwen2.5vl:3b measured at ~2.6 GiB resident on an M3 Pro (Metal); CPU-only on ARM is **not measured** |
| — embeddings (nomic-embed-text) | in Ollama | — | ~0.3 GiB | Ollama on-disk size; one model at a time |
| Caddy | 128 MiB | 13 MiB | < 0.1 GiB | estimate |
| **Sum** | **9.9 GiB** | **~0.4 GiB** | **~5–7 GiB** | |
| Host OS + Docker | — | — | ~0.6–1 GiB | estimate; plus a 4 GiB swap file |

The limits fit 12 GiB with about 1.5–2 GiB of headroom for the host. CPU
limits (8 in total) are caps on 2 OCPUs, not reservations; one run and one
model at a time keep real use near 2 cores during inference.

Disk (100 GB boot volume of the 200 GB free allowance):

| Item | Size | Basis |
|---|---|---|
| Docker images: ollama 3.61 GB, clickhouse 507 MB, worker 394 MB, api 340 MB, postgres 300 MB, caddy 49 MB, redis 40 MB | 5.2 GB | measured (arm64) |
| Build cache after building on the VM | 1–2 GB | estimate; `docker builder prune` reclaims it |
| Ollama models | 5.8 GB | Ollama on-disk sizes (0.40 + 1.93 + 3.20 + 0.27 GB) |
| whisper.cpp `ggml-base` | 0.15 GB | measured |
| Postgres after migrations | 50 MB | measured; grows with runs |
| Artifacts | ≤ 5 GB | `QUOTA_GLOBAL_STORAGE_BYTES`, 7-day retention |
| ClickHouse traces | small; 30-day TTL | configured |
| Ubuntu 24.04 | 3–5 GB | estimate |
| **Total** | **about 20–25 GB** | well inside 100 GB, including local backups |

Preserved: one worker, one run at a time, one resident model
(`OLLAMA_MAX_LOADED_MODELS=1`), bounded inference concurrency, daily
quotas, BYOK. **Whether the complete stack with models fits and performs on
the A1 VM is not established until it runs there.**

## 7. Remaining tasks

**Cloud-independent tasks completed:**

- native ARM64 suites;
- image builds;
- container audit and stack rehearsal;
- backup, restore and rollback rehearsal;
- secret and restricted-asset re-verification;
- three deployment-script defects and one rollback-procedure defect fixed;
- runbook commands for the VM written.

**Oracle-dependent validation:**

- provisioning and A1 capacity;
- SSH and firewall (including Oracle's `FORWARD` rules);
- DNS and Let's Encrypt;
- model download;
- capability probes;
- real CPU-only inference and whisper latency;
- memory and disk with models resident;
- backup copied off the VM and restored there;
- idle-reclamation behaviour.

**Vercel-dependent validation:**

- a preview with the `/api` rewrite (needs removal of the opt-out line);
- `Set-Cookie` passthrough;
- upload body size and the 120 s timeout;
- caching;
- the CSP with the API and `wss://` hosts;
- production promotion.

**Optional future improvements (not started):**

- gitleaks in CI, once approved;
- a health check for the worker and Caddy containers;
- making `/app` read-only for the runtime user (it is owned by uid 10001
  today);
- an image-pinning scheme (`stagehand-api:<commit>`) to make rollback a
  tag switch.
