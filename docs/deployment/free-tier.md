# Free-tier deployment plan and cost analysis

This is preparation only. **Nothing has been deployed**, and no service has
been bought or signed up for. Public deployment needs separate
authorization.

The budget target is **$0 per month, and at most $10**.

> **Superseded for deployment by the cloud profile (Phase 60).**
> [cloud.md](cloud.md) and `docker-compose.cloud.yml` run the full
> architecture, **ClickHouse included**, on the same Oracle A1 VM, with only
> Caddy exposed. The upgrade procedure for the existing Vercel site is in
> [upgrade-runbook.md](upgrade-runbook.md). The cost analysis and options
> below still apply. `docker-compose.freetier.yml` (traces in Postgres, no
> ClickHouse) remains a fallback for hosts with less memory.

## What "free" has to cover

Real AI on the free tier means running the models ourselves. That rules out
paid APIs, and it is what the product promises: "explore genuine AI
functionality for free within available resources". The stack therefore
needs, on one host:

| Component | Memory (approx.) | Notes |
|---|---|---|
| Postgres + Redis | ~0.5–1 GB | traces go to Postgres in this profile (`TRACE_STORAGE=postgres`); ClickHouse is off |
| API + worker | ~0.5 GB + up to 1.5 GB | OCR, PDF rendering and whisper.cpp run inside the worker |
| Ollama, one model loaded at a time | 0.5–3.5 GB | qwen2.5:0.5b ≈ 0.4 GB, qwen2.5:3b ≈ 2 GB, qwen2.5vl:3b ≈ 3.2 GB, nomic-embed-text ≈ 0.3 GB (on-disk sizes; resident use is similar) |
| **Total** | **about 6–8 GB peak** | `OLLAMA_MAX_LOADED_MODELS=1` keeps a single model resident |

Some free tiers that look attractive do not fit:

- **Render:** free web services sleep after 15 minutes, and there is no free
  background-worker type ([Render free tier](https://hostafrica.co.za/blog/web-development/render-free-tier-hcode/)).
  Stagehand's worker must run continuously.
- **Upstash Redis:** the free tier is 500K commands per month
  ([Upstash](https://upstash.com/blog/redis-new-pricing)). The worker's
  stream reads, heartbeats and lease renewals would use that in days, so
  Redis has to run next to the worker.
- **Neon:** the free plan has 100 CU-hours per project per month and 1 GB of
  storage ([Neon FAQ](https://neon.com/faqs/free-plan-limits-and-quotas)).
  Usable as the database, but it saves nothing once a VM already runs
  Postgres. It also adds a network hop to every checkpoint write.
- **Managed inference or GPUs** are not free at any useful level.

## Options

| Option | Monthly cost | Fits the stack? | Caveats |
|---|---|---|---|
| **A. Vercel Hobby (web) + Oracle Cloud Always Free Ampere A1 VM (everything else)** | **$0** | Yes: 2 OCPU / 12 GB ARM (reported current allowance; previously 4 / 24) | Reports from mid-2026 say the allowance was cut to 2 OCPU / 12 GB and that sign-ups are often rejected ([InfoQ](https://www.infoq.com/news/2026/07/oracle-cloud-free-tier-limits/), [terminalbytes](https://terminalbytes.com/oracle-cloud-free-tier-changes-2026/)). The official page may still show older figures ([Oracle docs](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm)). Idle instances can be reclaimed (below 20% use over 7 days). Inference is CPU-only, so it is slow (see below). Vercel Hobby is for personal, non-commercial use; check their terms. |
| B. Vercel Hobby + Hetzner CAX21 (4 vCPU / 8 GB ARM) | ~€10.49 excl. VAT (≈ €12.69 with 21% VAT) | Yes, tightly (8 GB) | Over the $10 cap once VAT applies ([aihostinglab, Nov 2026](https://aihostinglab.com/providers/hetzner/price-increase-2026/), [Better Stack](https://betterstack.com/community/guides/web-servers/hetzner-cloud-review/)). Availability has varied. |
| C. Your own machine + a free tunnel (e.g. Cloudflare Tunnel) | $0 (plus electricity) | Yes | Up only while your machine is. Fine for demos; not a service. |
| D. Split managed free tiers (Render + Neon + Upstash) | not $0 | No | No free worker; the Redis free tier is too small (see above). |

**Recommendation:** option A, using `docker-compose.freetier.yml` and
`.env.freetier.example`, at an expected **$0 per month**.
- If Oracle capacity cannot be obtained, use option C for demos. That is
  also $0.
- Option B is the only paid fallback researched, and it costs about
  $12–14 a month. That is over the $10 limit, so it needs your decision.
- No option includes a paid model API. Users who want hosted frontier models
  bring their own key, and **their provider bills them**, not the platform.

These prices and limits come from public pages as of December 2026 and
change often. Check them on the provider's own pricing page before acting.

## Performance expectations (honest)

Every latency in this repository was measured on an **Apple M3 Pro (GPU via
Metal)**: the evaluation (`apps/worker/evals/multimodal/README.md`) and the
workflow runs (`docs/workflows/multimodal.md`). A 2-OCPU ARM VM runs models
on the CPU only. **It has not been measured.** Expect it to be several times
slower, especially for vision: one image on qwen2.5vl:3b is about 1,100 input
tokens. That is why the free-tier profile:

- allows one heavy job at a time (`OLLAMA_MAX_CONCURRENCY=1` and the vision,
  whisper and OCR concurrency limits set to 1);
- keeps daily quotas small and sets a platform-wide cap, so one VM is never
  overcommitted. For example: 15 vision requests per user and 200 for the
  platform each day, 150 model requests per user and 2,000 for the platform,
  and 600 s of audio per user;
- limits uploads (10 MB, 10 PDF pages, 180 s of audio) and keeps files for 7
  days.

Measure on the real VM before publishing any latency figures.

## Free, BYOK and self-hosted, on the same deployment

1. **Stagehand Free:** local models, with daily quotas that reset at 00:00
   UTC. When a quota runs out, the API returns 429 with the reset time and
   three options: wait, use your own key, or self-host.
2. **BYOK:** the user's own OpenAI, Anthropic or Gemini key, or any
   OpenAI-compatible endpoint, stored sealed (the API cannot read it back).
   A step uses it only when the user chooses it:
   - the step names it; or
   - the step is in auto mode, the key allows auto-routing, and the hosted
     quota has run out (traced as `resource_switched`).
3. **Self-hosted:** see [self-hosting.md](self-hosting.md).

There are no pricing tiers or subscriptions, and no claim of unlimited hosted
usage. The existing Stripe integration stays in test mode only and is not
part of this release.

## Deploying (once authorized)

Use the cloud profile: [cloud.md](cloud.md) for the VM and
[upgrade-runbook.md](upgrade-runbook.md) for the Vercel side (a same-origin
`/api` rewrite, `VITE_API_BASE_URL=/api`, `VITE_WS_BASE_URL=wss://API_HOST`,
a preview deployment first). The earlier steps in this file pointed the web
app at the API's URL directly; that needs a cross-site refresh cookie, which
browsers increasingly block, so it is no longer recommended.
