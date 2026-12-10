# Cloud deployment profile (Phase 60)

**Status: prepared, not deployed.** Nothing has been provisioned, bought or
published. The upgrade procedure for the existing site is in
[upgrade-runbook.md](upgrade-runbook.md).

## Target

| Piece | Where | Cost |
|---|---|---|
| Web app | The **existing** Vercel project at https://stagehand-omega.vercel.app (Hobby) | $0 |
| Everything else | One **Oracle Cloud Always Free** Ampere A1 VM: API, worker, Postgres, Redis (AOF), ClickHouse, Ollama, Tesseract, whisper.cpp, Caddy | $0 |
| Domain for the API | A free subdomain from a dynamic-DNS service, or one you already own | $0 (a bought domain costs about $1 a month) |

**Oracle's allowance**, checked on the official page on 2026-12-03 (Always
Free Resources):

- **2 OCPUs and 12 GB in total** for A1 (1,500 OCPU-hours and 9,000 GB-hours
  a month).
- **200 GB** of block storage.
- **Idle instances can be reclaimed** when, over 7 days, the 95th-percentile
  CPU, the network and the memory use are all below 20%.

Capacity is not guaranteed. Sign-up and instance creation are often refused
in busy regions. If no A1 instance can be created, there is no option under
the $10 cap that runs the whole architecture. See
[free-tier.md](free-tier.md) and the runbook for options.

## What `docker-compose.cloud.yml` changes

| Concern | How |
|---|---|
| Network exposure | Only Caddy publishes ports (80/443). Postgres, Redis, ClickHouse, the API and Ollama have **no host ports**. Checked with `docker compose config`: the only published ports are Caddy's. |
| HTTPS and WebSockets | Caddy gets certificates itself. `reverse_proxy api:8000` carries `/ws/runs/*` upgrades. `/metrics` returns 404 publicly. |
| Secrets | Every data store needs a password (`${VAR:?}` refuses to start without one). `scripts/cloud/check_env.sh` refuses placeholders, short secrets, a platform OpenAI or Anthropic key, open sign-up and loopback BYOK. It prints names only. |
| Queue durability | Redis uses `--appendonly yes --appendfsync everysec`, `noeviction` and a 256 MB cap. Runs are also recoverable from Postgres (durable execution). |
| ClickHouse | Kept. 1 GiB server cap plus a 1.5 GiB container limit, a 30-day TTL, and spill to Postgres during outages ([clickhouse-stability.md](../clickhouse-stability.md)). |
| Memory | Limits: Postgres 768M, Redis 384M, ClickHouse 1.5G, API 640M, worker 1.5G, Ollama 5G, Caddy 128M. That is 9.9 GiB (10,112 MiB) of 12. Idle on ARM64 without a model the whole stack used about 0.4 GiB ([deployment-validation.md](../release/deployment-validation.md)). **Add a 4 GiB swap file** on the host. |
| Scheduling | 1 worker, 1 run at a time, 1 model resident, `OLLAMA_NUM_CTX=4096`, `MAX_OUTPUT_TOKENS=512`, no new runs below 1.2 GB free ([scheduling.md](../scheduling.md)) |
| Abuse limits | `SIGNUP_MODE=invite`, `MAX_USERS=50`, daily quotas, upload, page and audio caps, rate limits ([phase 61](#public-access-phase-61)) |
| Shutdown | `stop_grace_period`: worker 30 s (drains and hands off), API 30 s, Postgres 60 s |
| Health | Health checks on every service; start order postgres/redis/clickhouse → api (runs migrations) → worker, and ollama → worker |

## ARM64

- **Images:** every image in the profile publishes `linux/arm64`. Checked
  with `docker buildx imagetools inspect` on 2026-12-03: postgres:16-alpine,
  redis:7-alpine, clickhouse-server:24-alpine, ollama/ollama:0.40.18,
  caddy:2.8.4-alpine, python:3.12-slim and debian:bookworm-slim.
- **Builds:** the API and worker images built for `linux/arm64` (Apple
  Silicon Linux VM) in Phase 52. Tesseract 5.5.0, whisper.cpp v1.9.5 (built
  from source with `GGML_NATIVE=OFF`) and pypdfium2 worked inside the worker
  container.

- **Native ARM64 CI (2026-12-10).** On GitHub's free `ubuntu-24.04-arm`
  runner (4 vCPU, 16 GB; not Ampere/Oracle hardware): both images build
  natively; the API and worker suites pass on aarch64 with Tesseract,
  whisper.cpp and ClickHouse present; and the whole cloud stack ran from
  these compose files with 64 of 64 rehearsal checks passing. Those checks
  cover exposure, TLS, guards, OCR, whisper and RLIMIT_AS in the image,
  Redis AOF, backup/restore and rollback
  ([deployment-validation.md](../release/deployment-validation.md)).

**Not verified (needs the VM):**

- real Ollama inference on ARM64 (CI downloads no model) and CPU-only
  latency on Ampere;
- memory with a model resident;
- Oracle networking, Let's Encrypt and idle reclamation.

## Steps (once authorised)

1. **Create the VM.** Ampere A1 with 2 OCPU / 12 GB, Ubuntu 24.04 (arm64), a
   100 GB boot volume. In the security list, open TCP 22 (your IP only), 80
   and 443.
2. **Host.** Install Docker Engine and the compose plugin. Add swap:
   `fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile`,
   plus an `/etc/fstab` entry. Enable unattended security updates.
3. **Code.**
   - `git clone` the existing repository (do not fork it into a new one).
   - `cp .env.cloud.example .env`.
   - Fill in every value, then run
     `scripts/cloud/check_env.sh .env`.
   - Generate the credential keys with `scripts/credential_keys.py` and back
     up the private key.
4. **DNS.** Point `STAGEHAND_DOMAIN` (an A record) at the VM's public IP.
5. **Start.**
   `docker compose -f docker-compose.yml -f docker-compose.cloud.yml --profile app --profile ollama up -d --build`.
   The builds take a while on 2 OCPUs. Run one build at a time.
6. **Models.** `scripts/cloud/install_models.sh` (about 5.9 GB).
7. **Probes.** Run the capability probes on this host, so `verified` states
   describe this machine. Probe results are bound to model digests:
   `docker compose … exec worker python -m worker.ai.probe`.
8. **Check.**
   - `curl https://$STAGEHAND_DOMAIN/health`, `/health/db`, `/health/redis`
     and `/health/clickhouse`.
   - Run the multimodal reference workflows
     (`apps/worker/demos/run_multimodal_workflows.py` against the public
     URL).
   - **Measure latency** before publishing any numbers.
9. **Vercel.** See [upgrade-runbook.md](upgrade-runbook.md): the `/api`
   rewrite, environment variables and a preview deployment first.

## Operations

- **Backups.**
  - `scripts/cloud/backup.sh` writes a Postgres dump (`pg_dump -Fc`), the
    uploaded files and the Redis AOF to `backups/<UTC time>/`. Copy them off
    the VM.
  - The **credential private key is not in any backup**: keep it in a
    password manager. Without it, stored personal keys cannot be opened, and
    users must enter them again.
- **Restore.** `scripts/cloud/restore.sh backups/<time>` replaces the
  database and uploads. It asks before doing anything. ClickHouse traces
  are exported and imported separately
  ([release-runbook.md §E–F](../release/release-runbook.md#e-backup-rehearsed)).
  The whole cycle was rehearsed on ARM64 in CI.
- **Retention.** Artifacts are kept for 7 days and traces for 30. The quota
  ledger is pruned after 35 days. All of this runs every 15 minutes in the API.
- **Monitoring.**
  - `docker compose … ps` and the `/health/*` endpoints.
  - Worker metrics over the compose network only:
    `stagehand_trace_events_spilled_total`,
    `stagehand_worker_memory_deferrals_total`.
  - `free -m` and `docker stats` on the host. An external uptime checker
    on `/health` is free.
- **Reclamation guard.** A lightly used demo may count as "idle" (all of
  CPU, network and memory below 20% for 7 days). The resident model and
  ClickHouse keep memory above 20% of 12 GB (about 2.4 GB) only while a
  model is loaded. This is not guaranteed; watch for Oracle's reclamation
  notice emails.
- **Upgrades.** Run `git pull`, then `up -d --build`. The API applies
  migrations on start; every migration in this release is additive.
- **Rollback.** Downgrade the schema with the current image before starting older code ([release-runbook.md §G](../release/release-runbook.md#g-rollback-of-the-vm-code)).

## Public access (Phase 61)

See [security.md](../security.md) and the runbook for:

- sign-up control: invite codes, `MAX_USERS`;
- the authentication architecture: a same-origin `/api` rewrite on Vercel,
  with the refresh cookie scoped by `COOKIE_PATH=/api/auth`, WebSockets
  direct to the API with the token in the subprotocol, and uploads
  optionally direct with the bearer token;
- the remaining public risks.
