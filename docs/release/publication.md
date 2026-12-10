# Publication of the release branch and deployment prerequisites (Phase 88), 2026-12-03

The sanitized release branch was pushed to the existing public repository and
CI ran on it. Nothing was merged, deployed, provisioned or bought. `main`, the
tag `v0.1.0-alpha` and every deployment are unchanged.

## What was published

| | |
|---|---|
| Repository | https://github.com/mukesh-durga/stagehand (public, owner `mukesh-durga`, default branch `main`) |
| Branch | https://github.com/mukesh-durga/stagehand/tree/release/multimodal-runtime |
| Pushed commits | First push `c10310a05922c3840610e9323490da78d853fdc9` (106 commits on public `main`, `591f9d1`, unchanged). Second push `dc7c68386e15c9add29412b812fe003da98c023c` (the CI fix), a fast-forward; then this documentation commit, also a fast-forward. No force push |
| Command | `git push --no-follow-tags --set-upstream origin refs/heads/release/multimodal-runtime:refs/heads/release/multimodal-runtime` |
| Not published | `enhancement-iii` (`bcd192d`), the tag `backup/enhancement-iii-2026-12-03`, every other local branch and tag. Checked with `git ls-remote origin` after the push: `main`, `release/multimodal-runtime` and `v0.1.0-alpha` only |

**Differences from the accepted release candidate (`636306d`).** Two
commits before the push, documentation after it:

- `1ad860f` `apps/web/vercel.json`: `"git": {"deploymentEnabled":
  {"release/multimodal-runtime": false}}`, so the push did not start a Vercel
  preview deployment (see below). Remove it when a preview is authorised
  (runbook step 20).
- `c10310a` `.github/workflows/ci.yml`: the worker job prints skip reasons
  (`-rs`) and a new step runs the Linux-only memory-limit test verbosely and
  fails unless it passed.

## Checks before the push

| Check | Result |
|---|---|
| Remote is the right repository; `main` unchanged since the last check | `591f9d1`, as before; no other branches; no branch protection or rulesets |
| Release branch descends from public `main` | yes (`git merge-base --is-ancestor`) |
| Restricted files (15 paths, every version) reachable from the release branch | **0 of 15**; the same check finds 15 of 15 from `enhancement-iii` |
| Audio in the unpushed range | only the nine Piper clips |
| Secret scan of all reachable history (2,086 text blobs, 118 commit messages, including the public base) | the same 8 rule groups as Phase 83; every hit a documented synthetic fixture. Independent scanner: none installed; installing gitleaks was refused by the permission check in Phase 82 and needs the owner's approval |
| The six `.webm` recordings | see below |

### The recordings

Six screen recordings (3 in `docs/design-review/…/recordings`, 3 in
`docs/release/recordings`), one version each in history.

- **Audio:** none. Every file has a single VP8 or VP9 video track and no audio
  track (container codec IDs). They were made with Playwright `recordVideo`,
  which records no sound, so they cannot contain macOS speech.
- **Text:** one frame per second (123 frames) decoded in headless Chrome and
  OCR'd with Tesseract. The only addresses are the seeded
  `demo@stagehand.local` and the generated review account `refine-20261203@ex…`
  (shown truncated). No key formats, connection strings or tokens; sign-in
  passwords are masked.
- **Imagery and claims:** contact sheets of every recording were reviewed by
  eye. They show only Stagehand's own interface. The benchmark figures in the
  landing recording (120/120, 5,125/5,125, 3.3×, 24 ms) match the current
  landing source and carry their "measured on one laptop, mostly mock
  inference" caption.
- **Verdict:** publishable; none excluded.

## Deployment triggers

| Trigger | Finding | Effect of the push |
|---|---|---|
| GitHub Actions | One workflow, `ci.yml`; triggers include `release/**`. Public `main` has no `.github` directory, so no workflow had ever run here. Standard GitHub-hosted runners, free for public repositories | CI ran (below) |
| Vercel Git integration | Installed: `vercel[bot]` created a Production deployment for each of the last five pushes to `main`. Root Directory is `apps/web` (production serves that file's SPA rewrite). By default Vercel builds a preview for every other branch | Opted out for this branch in `vercel.json`. After the push: no Vercel deployment, no commit status; the Vercel check suite stayed empty (`queued`, no runs) |
| Render | Render's GitHub app is installed (it received a check suite). `render.yaml` names no branch or preview settings, so the service follows its linked branch (`main` by default) | None (no run, no deployment). Not verifiable from here: the dashboard's branch and auto-deploy setting |
| Webhooks, environments, rulesets | No repository webhooks; one environment, `Production`, with no protection rules; no rulesets | none |
| Infrastructure, paid resources | Nothing in the repository provisions infrastructure | none |

**Before any merge into `main` [owner]:** a merge would make Vercel build a
production deployment of the new web app, and, if Render auto-deploys `main`,
Render would run `preDeployCommand: alembic upgrade head` against the
production Neon database and then start the new API. With `render.yaml`'s
values the new start-up guard accepts the configuration (checked locally:
no fatal problem, one warning about open sign-up), so the new API would
replace today's backend. If the dashboard still has `JWT_EXPIRES_MINUTES=1440`,
the new API refuses to start. Turn Render auto-deploy off first (runbook
step 1).

## Remote CI

GitHub-hosted `ubuntu-latest` runners (image Ubuntu 26.04, **x86-64**),
free for public repositories. No paid or larger runners.

| Run | Commit | Result |
|---|---|---|
| [47260462041](https://github.com/mukesh-durga/stagehand/actions/runs/47260462041) | `c10310a` | **failure**: `worker` 1 failed, 604 passed, 9 skipped; the five other jobs passed |
| [47261132742](https://github.com/mukesh-durga/stagehand/actions/runs/47261132742) | `dc7c683` | **success**: all six jobs |

Jobs in the passing run:

| Job | Result |
|---|---|
| `api` | ruff clean; `alembic upgrade head` to `0024_trace_event_spill` on a fresh Postgres 16; **450 passed** (with Postgres, Redis and ClickHouse services) |
| `worker` | ruff clean; migrations; **606 passed, 9 skipped**; Linux memory-limit step: `test_address_space_limit_stops_a_runaway_child PASSED`; benchmark smoke (real worker processes, mock inference) passed |
| `web` | **116 passed**; type check and production build; browser-test type check |
| `e2e-smoke` | **14 passed** (Playwright, one worker, isolated stack, mock inference) |
| `security` | `pip-audit` on the API and worker dependency sets: no known vulnerabilities; `npm audit --omit=dev`: 0 |
| `docker` | `stagehand-api` and `stagehand-worker` images built (linux/amd64); packaged data present in the API image |

**The failure and its fix.** `test_trace_spill.py::test_consumer_uses_lazy_client_when_clickhouse_is_down_at_start`
assumed ClickHouse was enabled, which is the default and how the laptop runs.
CI's worker job sets `CLICKHOUSE_ENABLED=false`, where `_build_clickhouse()`
correctly returns `None`. Reproduced locally with that variable (1 failed),
fixed in the test (`dc7c683`, which pins the settings it exercises and adds a
test for the disabled path), then 11/11 in both settings and green on CI. No
application code changed and no assertion was weakened.

**Skipped in CI (9), never configured there:** three opt-in live-model tests
(need local Ollama), three Tesseract tests and one whisper.cpp test (neither
is installed on the runner), and one ClickHouse timestamp test (the worker
job has no ClickHouse service). All nine ran and passed on the laptop in
Phase 83. Installing Tesseract and whisper.cpp in CI would cover them on
Linux; not done, as it is not release-blocking.

**Still unverified:**

- **ARM64.** Every CI job ran on x86-64, so the images and tests are not
  proven on Ampere A1. GitHub offers free `ubuntu-24.04-arm` runners for
  public repositories. A `docker` job on that runner would cover the
  image builds; not added, because it is new CI scope rather than a fix.
  Otherwise the first ARM64 build is on the VM (runbook step 17).
- **CPU-only inference latency on A1:** unmeasured.
- **Vercel rewrite behaviour:** unmeasured; needs a preview.

## Production safeguards (reviewed again)

| Requirement | Where it holds |
|---|---|
| `BYOK_ALLOW_LOOPBACK_ENDPOINTS` off in public production | `.env.cloud.example` and `.env.freetier.example` set `false`; the API start-up guard refuses `true` when `APP_ENV=production` |
| Internal services not exposed | cloud profile: only Caddy publishes ports (80/tcp, 443/tcp, 443/udp); Postgres, Redis, ClickHouse, the API and Ollama have `ports: !reset []` or none |
| Secure cookies, strong secrets | API guard refuses `COOKIE_SECURE=false`, non-https front-end URL, `*` or http CORS, known or low-entropy JWT secrets, default database and ClickHouse passwords, malformed credential keys, short webhook and metrics secrets, live Stripe keys |
| Mock inference cannot become the production default | worker guard refuses `MODEL_PROVIDER=mock`, or `auto` without a key, unless `ALLOW_MOCK_INFERENCE=true` is set on purpose |
| BYOK never falls back to platform credentials | `test_fallback_stays_on_the_users_credential` and `test_revoked_credential_fails_without_substitution` (worker suite) make the platform provider raise if it is ever called |
| Free-tier limits | `check_free_tier_safety` at worker start; durable quotas (`QUOTA_*`) |
| ClickHouse and real inference stay in the target deployment | cloud profile: `TRACE_STORAGE=clickhouse`, `CLICKHOUSE_ENABLED=true`, Ollama with qwen2.5 text and vision models, whisper.cpp, Tesseract |

No change was needed.

## Existing production (read-only, 2026-12-03 22:35 EST)

| Piece | State |
|---|---|
| Web | Vercel, https://stagehand-omega.vercel.app, production branch `main`, last built from `591f9d1` (cache age about 4.8 days). Calls `https://stagehand-api.onrender.com` directly. Unchanged by this work |
| API | Render free web service in `hosted_demo` mode (mock AI, runs inside the API, no worker). `/health` ok after a 27 s cold start |
| Postgres | Neon; `/health/db` connected |
| Redis | **Still broken**: `/health/redis` → `unavailable` (the Upstash host does not resolve). Live streaming does not work on today's site |
| ClickHouse | disabled in hosted-demo mode |

Not visible without the owner's dashboards: Vercel environment variables and
Node version, the Render service's branch, auto-deploy and environment, the
Neon database's Alembic revision and size.

## Routing the existing URL to the new backend

The plan keeps https://stagehand-omega.vercel.app. Vercel rewrites `/api/*`
to the VM so the refresh cookie stays first-party; WebSockets and, if needed,
uploads go straight to the VM.

| Concern | Through the `/api` rewrite | If the preview shows it does not work |
|---|---|---|
| Sign-in cookie (`Set-Cookie`, `Path=/api/auth`, `HttpOnly; Secure; SameSite=lax`) | undocumented by Vercel for external rewrites; test first (runbook step 22) | Cross-site cookie: `COOKIE_SAMESITE=none`, `VITE_API_BASE_URL=https://<api host>`. Works where third-party cookies are allowed; Safari and browsers that block them would ask users to sign in again after a reload. A custom domain shared by web and API would fix this properly, but it changes the public URL, so it is the owner's decision |
| Uploads | body limit undocumented; 120 s origin timeout | `VITE_UPLOAD_BASE_URL=https://<api host>`: direct upload with the bearer token (no cookie needed) |
| WebSockets | not used: the client connects to `wss://<api host>` directly | — |
| Long requests | runs stream over the WebSocket; no `/api` call should take 120 s | direct uploads |
| Caching | the API sends `Cache-Control: no-store` (previews `private`) | — |
| Hobby fair use | "Proxies and VPNs" is listed as never fair use; whether an app's own API rewrite counts is not stated | Send all API traffic directly to the VM with the cross-site cookie above, or ask Vercel |

Preview validation is runbook steps 20–29 against a preview URL; it needs
the VM first.

## What the owner needs to provide

- **Oracle:** a Free Tier account in a home region with A1 capacity; the
  console settings in the [runbook's checklist](release-runbook.md#oracle-console-checklist-steps-69).
- **DNS:** an API host name (free dynamic DNS, or a domain at about $1 a month).
- **Vercel (read, then change for Preview only):** Node version, environment
  variables, preview protection; later the four `VITE_*` values.
- **Render:** the linked branch and auto-deploy setting (turn it off before
  any merge); the current `JWT_EXPIRES_MINUTES`.
- **Neon:** a backup before any migration.
- **GitHub:** permission to install gitleaks (or another scanner) if an
  independent secret scan is wanted.

## Final cloud-independent validation (2026-12-10)

Pushed fast-forward to this branch only (`9b2d39b..3e4b86b`, then docs):
native ARM64 CI jobs, the cloud-stack rehearsal, and fixes to
`backup.sh`/`restore.sh`/`install_models.sh` (Compose profiles) and the
`ACME_EMAIL` requirement. Before each push: fast-forward of the remote
branch, `main` still `591f9d1`, the Vercel opt-out line present, 0
secret-scan hits in the new commits. After the pushes: no deployment and no
commit status on the new commits. Results:
[deployment-validation.md](deployment-validation.md).
