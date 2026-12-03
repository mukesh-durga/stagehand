# Release and deployment runbook (Phase 86)

**For the next, separately authorised session.** Nothing here has been done:
no push, merge, provisioning, purchase or deployment. Steps marked **[owner]**
need the owner's accounts, credentials or decision. Details that already
exist are linked rather than repeated: VM procedure in
[cloud.md](../deployment/cloud.md), web and data migration in
[upgrade-runbook.md](../deployment/upgrade-runbook.md).

Production stays at **https://stagehand-omega.vercel.app**, in the existing
Vercel project and the existing GitHub repository. No new site or project.

## Facts this runbook relies on (checked 2026-12-03)

| Fact | Source |
|---|---|
| Oracle Always Free A1 is **1,500 OCPU-hours and 9,000 GB-hours a month = 2 OCPU / 12 GB**, as one VM or two; home region only; "out of host capacity" can last days | [Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm); Oracle's [free-tier data file](https://www.oracle.com/a/ocom/docs/oci-free-tier_v1.json) (re-read in this session) |
| 200 GB block storage in total (boot volumes included), 10 TB/month outbound, 20 GB object storage | same |
| An Always Free VM is reclaimable if, over 7 days, CPU p95, network and (A1) memory are all below 20% | same |
| After the trial, Always Free resources keep running without upgrading; nothing is charged unless the account is upgraded | [Free Tier overview](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier.htm) |
| OCI Budgets **alert**; they do not cap spending | [Budgets](https://docs.oracle.com/en-us/iaas/Content/Billing/Concepts/budgetsoverview.htm) |
| Vercel external rewrites time out after **120 s** (`ROUTER_EXTERNAL_TARGET_ERROR`, 502) | [Vercel limits](https://vercel.com/docs/limits) |
| Rewrites apply in order, first match wins; real files take precedence | [Rewrites](https://vercel.com/docs/routing/rewrites), [vercel.json](https://vercel.com/docs/project-configuration/vercel-json) |
| Rewrites to external origins may be cached when the origin sends cache headers; responses with `Set-Cookie` or requests with `Authorization` are not. The API sends `Cache-Control: no-store` (previews: `private`) | [CDN cache](https://vercel.com/docs/caching/cdn-cache); checked on the dev API |
| Hobby: 100 GB Fast Data Transfer a month; over the limit the project is **paused, not billed**; Hobby is for non-commercial use; the fair-use page lists "Proxies and VPNs" as never fair use (whether an app's own API rewrite counts is not stated) | [Hobby](https://vercel.com/docs/plans/hobby), [fair use](https://vercel.com/docs/limits/fair-use-guidelines), [terms](https://vercel.com/legal/terms) |
| **Not documented by Vercel** for external rewrites: `Set-Cookie` passthrough, request body limit, WebSocket upgrades, streaming | Step 21 tests each one |
| Production today: Render API (hosted demo, mock AI) up; Neon connected; Upstash Redis host **NXDOMAIN** on three resolvers; Vercel build from 2026-11-29 calling Render directly | read-only checks, [upgrade-runbook.md](../deployment/upgrade-runbook.md) §1 |

## Expected monthly cost

| Item | Cost |
|---|---|
| Oracle A1 VM, 2 OCPU / 12 GB, 100 GB boot volume (within 200 GB) | $0 (Always Free) |
| Vercel Hobby (existing project) | $0; paused, not billed, above limits |
| API host name | $0 with a free dynamic-DNS name, or about $1/month for a domain |
| Models | $0: local Ollama and whisper.cpp; BYOK users pay their own provider |
| **Total** | **$0 expected, about $1 at most**; hard cap $10 |

If Oracle has no A1 capacity, stop: the full architecture does not fit in
$10 a month elsewhere ([free-tier.md](../deployment/free-tier.md)). Do not
fall back to mock inference or drop ClickHouse.

## Steps

### Release

1. **Existing production inventory [owner].** In the dashboards (read only):
   Vercel project's production branch, root directory (`apps/web`), Node
   version and environment variables; Render service's environment
   (especially `JWT_EXPIRES_MINUTES`) and **auto-deploy setting**; Neon's
   database size and `alembic_version`. Write them down. If Render
   auto-deploys `main`, turn auto-deploy off before step 31: the new code
   refuses `JWT_EXPIRES_MINUTES` above 60 and would not start there.
2. **Verify the release branch locally.**
   ```bash
   git switch release/multimodal-runtime && git status --short   # clean
   git merge-base --is-ancestor origin/main HEAD && echo "fast-forward of public main"
   git log origin/main..HEAD --format= --name-only | grep -c -E 'design-references/|\.wav$'
   # expected: only the new Piper clips (9 paths); no design-references
   python3 scripts/release/scan_secrets.py HEAD --since origin/main
   ```
   The equivalence evidence is in [release-equivalence.md](release-equivalence.md).
3. **Release commit.** `git rev-parse HEAD` must equal the release commit
   named in the handoff. Do not use `enhancement-iii` or the tag
   `backup/enhancement-iii-2026-12-03`: they contain the restricted files.
4. **Push [owner].** Push this one branch only, never `--all`, `--tags` or
   `--mirror`:
   ```bash
   git push origin release/multimodal-runtime
   ```
   Vercel's Git integration may build a preview of it; that is harmless.
5. **GitHub Actions.** The push runs CI (`release/**` is a trigger). Open a
   pull request into `main` and require all five jobs green: `api`, `worker`,
   `web`, `security`, `docker`. The `docker` job is the first real image
   build since the shared laptop could not build them. Do not merge yet.

### Server

6. **Oracle account and compute prerequisites [owner].** Account in the
   chosen home region; Always Free tenancy; check Console → Limits, Quotas
   and Usage for A1 cores and memory. Create an OCI Budget with an email
   alert at $1 (alerts only; it does not stop spending). Do not upgrade the
   account unless you decide to.
7. **ARM64 instance [owner].** `VM.Standard.A1.Flex`, **2 OCPU, 12 GB**
   (any more is billable), Ubuntu 24.04 aarch64, 100 GB boot volume, in a
   VCN with a public subnet. Assign a public IPv4 (ephemeral is kept across
   stop/start; reserve one if the plan allows it at no charge). If "out of
   host capacity", try another availability domain or retry later.
8. **SSH.** Your own ed25519 key; `PasswordAuthentication no`,
   `PermitRootLogin no`; log in as `ubuntu`.
9. **Firewall.** Security list (or NSG) ingress: TCP 22 from your IP only;
   TCP 80 and 443 and UDP 443 from anywhere. Nothing else. Oracle's Ubuntu
   images also carry host `iptables` rules that allow only SSH: check with
   `sudo iptables -L INPUT -n` and allow 80/443 there (persist with
   `netfilter-persistent save`). Never open 5432, 6379, 8123, 9000, 11434 or
   8000: in the cloud profile only Caddy publishes ports (verified with
   `docker compose config`).
10. **Containers.** Docker Engine and the compose plugin from Docker's
    apt repository; `unattended-upgrades` on; 4 GB swap file
    ([cloud.md](../deployment/cloud.md) step 2).
11. **Persistent storage.** The named volumes (`pgdata`, `redis-data`,
    ClickHouse data, `artifacts`, Ollama models, `caddy-data`) live on the
    boot volume. Keep `backups/` there too and copy it off the VM (step 30).
    Watch `df -h`: models are about 5.9 GB.
12. **Environment secrets [owner].** `git clone` the repository,
    `git switch release/multimodal-runtime`, `cp .env.cloud.example .env`,
    fill every value (new random passwords of 24+ characters, a 48+
    character `JWT_SECRET_KEY`, invite codes, `STAGEHAND_DOMAIN`,
    `FRONTEND_URL` and `BACKEND_CORS_ORIGINS` = the Vercel origin,
    `COOKIE_PATH=/api/auth`, `SIGNUP_MODE=invite`, `MAX_USERS=50`,
    `MODEL_PROVIDER=ollama`, no OpenAI/Anthropic keys,
    `BYOK_ALLOW_LOOPBACK_ENDPOINTS=false`). Generate the credential key pair
    with `scripts/credential_keys.py` and keep the private key in a password
    manager. Then `scripts/cloud/check_env.sh .env` must pass. The API and
    worker also refuse unsafe production settings at start-up
    ([security.md](../security.md), "Production start-up guard").
13. **Database migration.** Back up Neon first and rehearse the restore and
    `alembic upgrade head` on a scratch database on the VM
    ([upgrade-runbook.md](../deployment/upgrade-runbook.md) §4.1, §4.3).
    Every migration to `0024_trace_event_spill` is additive.
14. **Model installation.** `scripts/cloud/install_models.sh`: qwen2.5:0.5b,
    qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text and the checksum-verified
    whisper model, one at a time (about 5.9 GB).
15. **ClickHouse startup.** Start the data services first and check them:
    `docker compose -f docker-compose.yml -f docker-compose.cloud.yml up -d postgres redis clickhouse`
    then `docker compose … ps` (all healthy).
16. **Redis startup.** Part of step 15. It runs with a password, AOF
    (`appendfsync everysec`), `maxmemory 256mb` and `noeviction`; check
    `docker compose … exec redis sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning info persistence' | grep aof_enabled`.
17. **Worker startup.** Build one image at a time on the VM (2 OCPU), then
    `--profile app --profile ollama up -d --build`. A worker with unsafe
    settings exits at once with the setting names in its log.
18. **API startup.** Same command; the API applies migrations on start.
    Then run the capability probes on this machine:
    `docker compose … exec worker python -m worker.ai.probe`. The whisper
    probe now reads a packaged clip, so it works without a speech
    synthesiser on Linux.
19. **HTTPS.** Point an A record for `STAGEHAND_DOMAIN` at the VM. Caddy
    obtains the certificate itself. Check `curl -sI https://$STAGEHAND_DOMAIN/health`
    (200, HSTS) and that `/metrics` returns 404 publicly.

### Web

20. **Vercel environment settings [owner].** In a commit on the release
    branch, add the `/api` rewrite **before** the SPA catch-all in
    `apps/web/vercel.json` (exact JSON in
    [upgrade-runbook.md](../deployment/upgrade-runbook.md) §4.4). Set for
    **Preview** first: `VITE_API_BASE_URL=/api`,
    `VITE_WS_BASE_URL=wss://<api host>`, `VITE_SIGNUP_INVITE=true`,
    `VITE_UPLOAD_BASE_URL` unset; Node 20.19+ or 22.12+. Add the preview
    origin to `BACKEND_CORS_ORIGINS` on the VM for the test.
21. **Preview deployment.** Let Vercel build the preview of the pushed
    commit. Check the built `index.html` CSP names the API and `wss://`
    hosts. Steps 22–29 run against the preview URL.
22. **Authentication.** Sign up with an invite code, sign in, reload (still
    signed in), sign out. In DevTools the sign-in response carries
    `Set-Cookie: stagehand_refresh=…; Path=/api/auth; HttpOnly; Secure;
    SameSite=lax`. If Vercel drops `Set-Cookie`, stop: use the cross-site
    fallback in the upgrade runbook §4.5.
23. **Uploads.** Upload a 20 MB PDF, an image and a WAV on the Files page;
    play the WAV preview (CSP `blob:` audio). If a large upload fails
    through the rewrite (body limit or the 120 s timeout), set
    `VITE_UPLOAD_BASE_URL=https://<api host>` (direct upload with the bearer
    token) and rebuild.
24. **WebSocket.** Run any workflow; the run page shows live events and
    DevTools shows the `wss://<api host>` connection upgraded (101). Runs
    stream directly from the VM, so Vercel's 120 s limit does not apply.
25. **Real inference.** Run a text workflow; the trace shows `qwen2.5:3b`
    (or `0.5b`) with real token counts, and Models lists the models as
    verified on this host. Record the latencies: CPU-only ARM speed is
    unmeasured.
26. **Multimodal workflows.** Clone and run the document, visual-triage,
    audio and cross-modal templates with the files from
    `apps/worker/demos/media/` (all redistributable). Expect page evidence,
    a vision JSON answer, a timestamped transcript and cited passages.
27. **Free quota.** Usage shows today's quotas. Then, briefly, restart the
    worker with `QUOTA_USER_INFERENCE_REQUESTS=0` (as demo E does,
    [workflows/multimodal.md](../workflows/multimodal.md)): a hosted-model
    run must stop with the quota reason, or in `auto` mode switch to the
    user's own key. Restore the value afterwards.
28. **BYOK security.** Save a dummy OpenAI-compatible key pointing at
    `http://127.0.0.1:11434/v1`: it must be refused (loopback is off in
    production). A private address and a plain-http public host must also
    be refused. A saved key shows only its last characters. Do not use real
    paid keys unless you decide to.
29. **ClickHouse traces.** The run page's timeline loads;
    `docker compose … exec clickhouse clickhouse-client --password "$CLICKHOUSE_PASSWORD" -q "select count() from stagehand.trace_events"`
    grows after a run.
30. **Backups.** `scripts/cloud/backup.sh`, then copy `backups/<time>` off
    the VM; restore it into a scratch database to prove it works. The
    credential private key is not in backups.

### Go live

31. **Production promotion [owner].** With CI green and steps 22–30 passed:
    set the same Vercel variables for **Production**; remove the preview
    origin from `BACKEND_CORS_ORIGINS`; move the data for real (suspend
    Render, final Neon dump, restore, upgrade; upgrade-runbook §4.3); merge
    the pull request into `main` (fast-forward) or promote the checked
    preview. Repeat steps 22–29 on https://stagehand-omega.vercel.app.
32. **Rollback.** Web: Vercel → Deployments → previous production
    deployment → Instant Rollback, after un-suspending Render (the old
    build calls Render directly). VM code: `git checkout <previous commit>`
    and `up -d --build api worker`. Data: `scripts/cloud/restore.sh`. Keep
    Render and Neon untouched for 14 days as the fallback
    ([upgrade-runbook.md](../deployment/upgrade-runbook.md) §5).
33. **Ongoing cost and health monitoring.** Monthly: Oracle cost analysis
    shows $0 and the A1 usage stays at 2 OCPU / 12 GB; the $1 budget alert
    has not fired; Vercel usage is under the Hobby limits. Weekly: `df -h`,
    `docker stats`, `/health/*`, a backup copied off the VM, and Oracle
    email for idle-reclamation notices (a quiet demo can look idle).

## Needs the owner

- Steps 1, 4, 6, 7, 12, 20, 31: accounts, credentials, DNS and the go-ahead.
- Decisions: the API host name (free dynamic DNS or a bought domain); whether
  to accept Vercel Hobby's non-commercial and fair-use terms for an API
  rewrite or send `/api` traffic directly to the VM; whether to upgrade the
  Oracle account (not needed for $0).

## Tests that only the target environments can do

ARM64 execution and CPU-only latency; the processor memory limit on Linux;
image builds and an image-level audit; Vercel's `Set-Cookie`, body size,
timeout and caching behaviour on a preview; a ClickHouse kill test on the
VM; backups and restores on the VM.
