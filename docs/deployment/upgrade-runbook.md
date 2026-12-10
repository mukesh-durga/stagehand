# Upgrade runbook: https://stagehand-omega.vercel.app (Phase 66)

**Status: prepared, not executed.** Nothing was pushed, deployed, provisioned
or bought. Every step below needs the owner's go-ahead and account access.
The VM side is in [cloud.md](cloud.md). The release candidate's step-by-step
version, with the release branch and the facts re-checked on 2026-12-03, is
[docs/release/release-runbook.md](../release/release-runbook.md).

**Re-checked 2026-12-03 (Phase 85, read-only):** `/health` and `/health/db`
on Render answer `ok`; `/health/redis` still fails, and its Upstash host name
returns NXDOMAIN from the system resolver, 1.1.1.1 and 8.8.8.8. The Vercel
site serves a build last modified 2026-11-29 that calls Render directly, with
none of the repository's `vercel.json` headers.

## 1. What runs today (observed read-only on 2026-12-03)

| Piece | Observed | How |
|---|---|---|
| Web | Vercel project at `stagehand-omega.vercel.app`. The served `index.html` has **no CSP `<meta>` tag**, so the build predates Phase 27. The bundle calls `https://stagehand-api.onrender.com`. | `curl` of `/` and the entry script |
| API | Render free web service, `DEPLOYMENT_MODE=hosted_demo` (mock AI, runs executed inside the API, no worker). `/health` took **27 s** (cold start); then fast. | `GET /health`, `/health/clickhouse` → `disabled` |
| Postgres | Neon; `/health/db` → connected | |
| Redis | **Broken.** `/health/redis` → `unavailable`: the Upstash host name no longer resolves (a free database removed after inactivity is the likely cause). Live run streaming does not work on the current site. | `GET /health/redis` |
| ClickHouse, worker, models | None | `render.yaml` |
| Old-build defect | `/health/redis` returns the internal host name in its error. Current code returns only `unavailable`. | |

Not visible from outside (check in the dashboards before starting): the
Vercel project's Node.js version and environment variables, the Neon
database's Alembic revision and size, and Render's environment.

The repository side:

- `apps/web/vercel.json` holds the static headers and the SPA rewrite.
- `render.yaml` is the hosted-demo blueprint.
- `.github/workflows/ci.yml` runs the `api`, `worker`, `web`, `security` and
  `docker` jobs on pushes to `main`, `runtime-hardening`, `enhancement-ii`
  and `enhancement-iii`.

## 2. Current versus target

| | Today | Target |
|---|---|---|
| Web | Vercel, old build, calls Render directly | Same Vercel project, new build, calls `/api` on its own origin (Vercel rewrite to the VM) |
| API, worker, Postgres, Redis, ClickHouse, Ollama, Tesseract, whisper.cpp | API only, on Render free; Neon; Upstash (dead) | One Oracle Always Free A1 VM, `docker-compose.cloud.yml` behind Caddy |
| AI | mock | real local models (CPU), BYOK optional |
| Traces | Postgres | ClickHouse, with Postgres spill during outages |
| Sign-up | open | invite codes, `MAX_USERS=50` |
| Refresh cookie | cross-site (`SameSite=None`) | first-party (`SameSite=Lax`, `Path=/api/auth`) |

## 3. Requirements and cost

| Item | Requirement | Expected cost |
|---|---|---|
| VM | Oracle A1, 2 OCPU / 12 GB, Ubuntu 24.04 arm64, 100 GB boot volume, 4 GB swap file | $0 (Always Free) |
| API host name | An A record to the VM: a free dynamic-DNS subdomain, or a domain you own | $0, or about $1 a month for a bought domain |
| Vercel | The existing Hobby project | $0 |
| Backups | Off-VM copy of `backups/` (your own machine or free object storage) | $0 |
| **Total** | | **$0 expected; at most about $1 a month** |

**If Oracle has no A1 capacity**, the complete architecture (ClickHouse and
real local models included) **cannot be hosted within $10 a month**:

- the next option measured in [free-tier.md](free-tier.md), Hetzner CAX21
  (8 GB), is about €12.69 with VAT;
- free container hosts sleep, or have no background workers;
- Upstash's free Redis is too small for the worker's stream traffic.

In that case, stop. Do not substitute mock inference or remove ClickHouse.
Keep the current site as it is and record the blocker.

## 4. Order of work

Backend first, the web app last; the current site keeps working until the
final switch.

### 4.1 Back up what exists (before anything else)

```bash
# Neon connection string from the Neon dashboard (never commit it).
export NEON_URL='postgresql://…'
pg_dump "$NEON_URL" -Fc --no-owner --no-acl -f stagehand-neon-$(date -u +%Y%m%dT%H%MZ).dump
pg_restore --list stagehand-neon-*.dump | head            # the dump is readable
psql "$NEON_URL" -Atc "select version_num from alembic_version"   # the deployed revision
psql "$NEON_URL" -Atc "select count(*) from users; select to_regclass('artifacts')"
```

- Keep the dump off the VM and off the repository.
- Also note Neon's own restore window in its dashboard.
- The hosted demo never stored uploaded files. If `to_regclass('artifacts')`
  is null, or the table is empty, there are **no artifacts to migrate**.

### 4.2 Build the VM

Follow [cloud.md](cloud.md) steps 1 to 8: VM, swap, `check_env.sh`,
`up -d --build` one build at a time, `install_models.sh`, probes, health
checks. Before starting, set these in `.env`:

```env
STAGEHAND_DOMAIN=api.<your-domain>
FRONTEND_URL=https://stagehand-omega.vercel.app
BACKEND_CORS_ORIGINS=https://stagehand-omega.vercel.app
COOKIE_PATH=/api/auth
COOKIE_SAMESITE=lax
COOKIE_SECURE=true
SIGNUP_MODE=invite
SIGNUP_INVITE_CODES=<one or more long random codes>
MAX_USERS=50
```

`BACKEND_CORS_ORIGINS` must name the web origin exactly. It is used for:

- CORS on direct uploads;
- the `Origin` check on `/auth/refresh` and `/auth/logout`.

Add the preview URL as well while testing a preview (4.5), then remove it.

### 4.2a Models

`scripts/cloud/install_models.sh` pulls the models one at a time into the
compose `ollama` container, then fetches the checksum-verified whisper
model: about 5.9 GB in all.

| Model | Role | On disk |
|---|---|---|
| `qwen2.5:0.5b` | light text, routing | ≈ 0.4 GB |
| `qwen2.5:3b` | strong text, tools, judge | ≈ 2 GB |
| `qwen2.5vl:3b` | vision | ≈ 3.2 GB |
| `nomic-embed-text` | retrieval embeddings | ≈ 0.3 GB |
| whisper model (`scripts/fetch_whisper_model.sh`) | speech | checksum-verified |

- Only one model is resident at a time (`OLLAMA_MAX_LOADED_MODELS=1`).
- After installing, run the capability probes on the VM
  (`docker compose … exec worker python -m worker.ai.probe`). The
  `verified` states then describe that machine; probe results are bound to
  model digests.
- `llama3.2:3b`, the local development judge, is not installed in the
  cloud profile; `qwen2.5:3b` serves as the judge.

### 4.3 Move the data (rehearse first)

1. **Rehearsal on the VM** (nothing public yet):

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T postgres \
     createdb -U stagehand stagehand_rehearsal
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T postgres \
     pg_restore -U stagehand -d stagehand_rehearsal --no-owner < stagehand-neon-*.dump
   # Point a one-off API container at the rehearsal database and migrate it:
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml run --rm --no-deps \
     -e DATABASE_URL=postgresql+psycopg2://stagehand:$POSTGRES_PASSWORD@postgres:5432/stagehand_rehearsal \
     api alembic upgrade head
   ```

   Every migration up to `0024_trace_event_spill` is additive. A downgrade
   that would drop data refuses unless explicitly allowed (Phase 28).
2. **Real move.**
   - Put the old API in read-only mode by suspending the Render service
     (a short outage of the demo).
   - Take a fresh dump and restore it into the VM's `stagehand` database the
     same way.
   - Restart the API: it runs `alembic upgrade head` on start.
3. **Sessions.**
   - Tokens issued before Phase 20 have no session id and are refused, so
     users sign in again.
   - Their accounts and workflows carry over. Use a new `JWT_SECRET_KEY`.
4. **BYOK.** The old site had no stored keys. Generate the credential key
   pair on the VM (`scripts/credential_keys.py`) and store the private key
   in a password manager.

### 4.4 Web app changes (a commit, after approval)

Vercel rewrites cannot read environment variables, so the API host goes
into `apps/web/vercel.json`. **The `/api` rule must come before the SPA
catch-all**:

```json
"rewrites": [
  { "source": "/api/:path*", "destination": "https://api.<your-domain>/:path*" },
  { "source": "/(.*)", "destination": "/index.html" }
]
```

Vercel project settings:

| Setting | Value |
|---|---|
| Node.js version | 20.x or 22.x. Vite 7 needs Node 20.19+ or 22.12+; 18.x will fail the build |
| `VITE_API_BASE_URL` | `/api` |
| `VITE_WS_BASE_URL` | `wss://api.<your-domain>` (WebSockets go directly to the VM) |
| `VITE_UPLOAD_BASE_URL` | unset at first; `https://api.<your-domain>` if uploads fail through the rewrite (4.5) |
| `VITE_SIGNUP_INVITE` | `true` |

The CSP is computed at build time from these values. Since Phase 63 a
relative `/api` base works, and the WebSocket and upload hosts are added to
`connect-src`. Check the built `index.html` for:

```text
connect-src 'self' https://api.<your-domain> wss://api.<your-domain>
```

### 4.5 Preview deployment (must pass before production)

Push the branch. With the Git integration, Vercel builds a preview URL (or
use `vercel deploy` without `--prod`). Set the four variables for the
**Preview** environment, and add the preview origin to
`BACKEND_CORS_ORIGINS` on the VM. Then check each item. None of these has
been verified against Vercel yet:

| Check | How | If it fails |
|---|---|---|
| Rewrite forwards `Set-Cookie` | DevTools → `POST /api/auth/signin` response has `Set-Cookie: stagehand_refresh=…; Path=/api/auth; HttpOnly; Secure; SameSite=lax` | Stop: the same-origin design does not hold on Vercel; fall back to the cross-site cookie (`COOKIE_SAMESITE=none`, `VITE_API_BASE_URL=https://api…`) and accept third-party-cookie limits |
| Session survives reload | Sign in, reload, still signed in (`POST /api/auth/refresh` 200) | as above |
| Upload size | Upload a 20 MB PDF on the Files page | Set `VITE_UPLOAD_BASE_URL` (direct upload with the bearer token) |
| Long request | A run longer than 2 minutes streams to the end over WebSocket; no request through `/api` should take that long | WebSockets are direct, so only very slow uploads are exposed to Vercel's 120 s origin timeout: use direct uploads |
| WebSocket | Run detail shows live events; DevTools → WS to `wss://api…` 101 | Check Caddy and the `wss://` variable |
| CSP | Browser console has no CSP violations on the builder, a live run and the Files page (audio Play) | Rebuild with the right variables |
| Health | `https://<preview>/api/health/db`, `/redis`, `/clickhouse` all `ok` | VM side |

### 4.6 CI

Before promoting, CI must be green on the pushed commit: the `api`,
`worker`, `web`, `security` and `docker` jobs. CI builds images on x86-64.
ARM64 builds happen on the VM itself (4.2).

### 4.7 Promote to production

1. Set the same variables for the **Production** environment in Vercel.
2. Merge to `main` (or "Promote to Production" on the checked preview).
3. On the production URL, repeat the checks in 4.5.
4. Keep the Render service and the Neon database **untouched for at least
   14 days** as the rollback target.

## 5. Rollback

| Situation | Action |
|---|---|
| New web build is broken | Vercel → Deployments → previous production deployment → **Instant Rollback**. The old build calls Render directly; un-suspend the Render service first. |
| VM API broken after a code update | Back up, downgrade the schema to the previous release's revision **with the current image**, then start the previous commit ([release-runbook.md §G](../release/release-runbook.md#g-rollback-of-the-vm-code)). A plain `git checkout` + rebuild does not start when a migration separates the releases: the old `start.sh` stops at `Can't locate revision` (rehearsed in CI). |
| Data problem on the VM | `scripts/cloud/restore.sh backups/<time>` (asks first). The credential private key is not in backups: keep it separately. |
| Abandon the migration | Vercel Instant Rollback, un-suspend Render. Neon still has the data as of the suspension. Writes made on the VM are not copied back. |

## 6. Blockers and open questions

| Kind | Item |
|---|---|
| Deployment prerequisite | An Oracle A1 instance (capacity is not guaranteed), an API host name, dashboard access to Vercel, Render and Neon |
| External validation | Vercel rewrite behaviour (`Set-Cookie`, body size, timeout); real ARM64 Ampere hardware; CPU-only inference and whisper.cpp latency on that VM |
| Known now | The current production Redis is gone, so live streaming on today's site is broken regardless of this upgrade |
| Known now | `render.yaml` had `JWT_EXPIRES_MINUTES=1440`, which this code refuses in production (max 60). Fixed to 15 in the blueprint (Phase 85); **check the value in Render's dashboard** and Render's auto-deploy setting before anything reaches `main`, or a redeploy of the old service on new code will not start |
| Budget | $0 expected. Without Oracle capacity, the full architecture does not fit in $10 a month |
