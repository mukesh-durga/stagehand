# Security Model

This is a review of what Stagehand enforces today. **It has not been
independently audited**, and nothing here claims enterprise-grade security.

## Tenant isolation

- **Ownership chain.** `users → workflows.owner_id (migration 0015) →`
  versions, runs, node checkpoints, tool receipts, eval results, usage events,
  routing stats (by `workflow_id`) and trace events (by `run_id`).
- **Server-side checks.** Every protected route authenticates
  (`Authorization: Bearer <JWT>`) and resolves ownership in the backend
  (`app/api/authz.py`).
- **404 for anything not yours.** Foreign and nonexistent ids both return
  **404**, so ids cannot be probed.
- **Owner-filtered listings:** `/workflows`, `/runs`, `/routing/stats`,
  `/usage/*`. `POST /routing/stats/reset` deletes only the caller's rows.
- **Diff** requires access to **both** runs.
- **WebSocket** (`/ws/runs/{id}`): the token travels as a subprotocol
  (`Sec-WebSocket-Protocol: bearer, <jwt>`) rather than in the URL, so it
  doesn't end up in access logs. Authentication and ownership are checked
  **before** the handshake is accepted. Close codes are 4401 (no or invalid
  token) and 4404 (missing or not yours).
- **Legacy rows.** Workflows created before migration 0015 have no owner and
  are visible to nobody. Claim them with
  `scripts/claim_orphans.py --email <user>`. Nothing is deleted.
- **Public routes:** `/health*`, `/auth/signup`, `/auth/signin`, and the
  cookie-authenticated `/auth/refresh` and `/auth/logout` (refresh cookie +
  CSRF token, checked in the handler). `/metrics` checks its own credentials.
  The interactive docs (`/docs`, `/redoc`, `/openapi.json`) are not served in
  production.
- **Authenticated, not owner-scoped:** `/templates` (a shared catalog;
  cloning creates a workflow owned by the caller) and `/tools`.
- **Platform administrators only (Phase 20, audit A-SEC-6):** `/ops/queue`,
  `/ops/workers`, the queue and worker sections of `/ops/overview` (`null` for
  other users), `/metrics` in production, and full trace metadata.
- **Admins are not tenant superusers.** An admin reads other tenants'
  workflows, runs and traces no more than any user can (404, tested). The
  role covers platform operations only.
- **Owner-level recovery stays with owners:** resuming a run, resolving an
  ambiguous tool receipt, replay and routing-stat reset act only on the
  caller's own runs and workflows.

**Regression tests:**

- `apps/api/tests/test_security.py`:
  - 16 direct-object-reference probes across every resource type, plus a
    WebSocket probe, all returning 404 with no side effects;
  - owner-scoped listings and reset;
  - a **route inventory**: every registered route is enumerated, and anything
    not on an explicit public list must depend on `get_current_user` or
    `require_admin`. Every protected route answers 401 to anonymous callers,
    and every admin route answers 403 to ordinary users. A new endpoint
    without authentication fails this test.

## Authentication and sessions (Phase 20)

| Piece | Where it lives | Lifetime | Notes |
|---|---|---|---|
| Access token (JWT, HS256) | **memory** of the web app; `Authorization: Bearer` | `JWT_EXPIRES_MINUTES` (15) | carries `sub`, `role`, `sid`; checked against the session **on every request** |
| Session (`auth_sessions`) | Postgres | `SESSION_DAYS` (14) | one per sign-in; revoking it ends all its tokens at once |
| Refresh token | **HttpOnly** cookie `stagehand_refresh`, `Path=/auth` (`COOKIE_PATH`, e.g. `/api/auth` behind a proxy prefix), `SameSite=lax` (configurable), `Secure` in production | rotated on every use | stored server-side only as SHA-256 |
| CSRF token | web app localStorage; sent as `X-CSRF-Token` | per session | HMAC-SHA256 of the session id with the server secret |

- **Passwords:** bcrypt, 8 to 128 characters. Sign-in runs bcrypt for unknown
  emails too, so timing does not reveal which accounts exist.
- **JWT checks:** the required claims are `exp`, `iat`, `sub`, `iss` and
  `sid`. The algorithm list is fixed, so `alg: none` and algorithm-confusion
  tokens are refused. The session must be unrevoked, unexpired and belong to
  `sub`. A token whose `sid` is another user's session is refused. Tokens
  issued before Phase 20 have no `sid` and are refused.
- **Expiry and revocation.** Session expiry and revocation take effect on the
  next request.
  - `POST /auth/logout` revokes the current session.
  - `POST /auth/logout-all` revokes all of the caller's sessions.
  - `GET /auth/sessions` lists them, and `DELETE /auth/sessions/{id}` revokes
    one (404 for anyone else's).
  - `python -m app.cli revoke-sessions <email>` is for operators.
- **Refresh rotation and replay protection** (`POST /auth/refresh`):
  - every use issues a new refresh token and marks the old one used, under a
    row lock;
  - presenting a used token **after** `REFRESH_REUSE_GRACE_SECONDS` (10) is
    treated as theft and **revokes the whole session**, so neither the thief
    nor the owner can continue;
  - presenting it **within** the window (two tabs refreshing at once) returns
    409 with no tokens and revokes nothing; the client retries with the cookie
    the winning response set;
  - tested with 8 parallel refreshes on separate connections: exactly one
    rotates. That test fails when the lock is removed.
  - **A-P36-1 (fixed, client only).** A browser used to abort a refresh
    response when the user navigated away mid-request. The server had
    rotated the token, but the browser kept the old cookie, so its retries
    got 409 and the user was signed out. Now:
    - the refresh is sent with `keepalive`, so the browser completes it and
      stores the rotated cookie even after the page unloads;
    - tabs refresh one at a time under a Web Lock;
    - a refresh that completes after sign-out is discarded.

    The server is unchanged: presenting a rotated token after the grace
    window still revokes the session (`e2e/auth-refresh.spec.ts`).
- **CSRF.** Only `/auth/refresh` and `/auth/logout` accept the cookie.
  - They require `X-CSRF-Token` to match the session's HMAC. Another site
    cannot read or forge it, and it is checked before reuse detection, so a
    cross-site request cannot trigger a revocation.
  - They also refuse an `Origin` header outside the allowed origins.
  - CORS allows only the configured origins, with credentials, so another
    origin cannot read a refresh response.
  - Every other endpoint authenticates with the bearer header, which browsers
    never attach automatically.
- **Cross-origin deployments.**
  - When web and API share a site (localhost; `app.example.com` with
    `api.example.com`), keep `COOKIE_SAMESITE=lax`.
  - When they are different sites, set `COOKIE_SAMESITE=none` (requires
    Secure, enforced at startup). CSRF protection then rests on the token and
    the Origin check.
- **WebSocket.** The access token is sent as a subprotocol and checked before
  the handshake, as before.
  - An open stream re-checks its **session** every 30 s and closes with 4401
    when it has been revoked or has expired (tested).
  - A stream may outlive its 15-minute access token, but not its session.
  - The client refreshes once on 4401 before giving up.
- **Roles.**
  - `users.role` is `user` or `admin`, read from the database on every request
    (a demoted admin's token stops working at once, tested).
  - No API sets it, and signup ignores a `role` field (tested). Operators use
    `python -m app.cli set-role <email> admin`.
- **Production secrets.** `APP_ENV=production` refuses to start unless
  `JWT_SECRET_KEY` is set, at least 32 characters, and not the dev default.
- **Tests:** `apps/api/tests/test_auth_sessions.py` (24) and
  `apps/web/src/lib/auth.test.ts` (6). Four mutations (CSRF check removed,
  session check removed, grace ignored, reuse not revoked) each fail at least
  one test.
- **Not implemented:** MFA, email verification, password reset, account
  lockout beyond rate limiting.

## API hardening

| Control | Setting | Behavior |
|---|---|---|
| Auth rate limit | `AUTH_RATE_LIMIT_PER_MINUTE` 10 | per client IP (before Phase 14 any `Authorization` header — even a random one — switched to a per-header bucket, so the limit was bypassable; audit A-SEC-1); 429 + `Retry-After` |
| Refresh rate limit | 3 × the auth limit | per client IP |
| Run / replay rate limit | `RUN_RATE_LIMIT_PER_MINUTE` 60 | per token |
| Eval rate limit (judge calls are expensive) | `EVAL_RATE_LIMIT_PER_MINUTE` 30 | per token |
| Queue admission | `MAX_INFLIGHT_RUNS`, `..._PER_WORKFLOW`, `..._PER_USER` 100 | atomic; 429 with scope |
| Body size | `MAX_REQUEST_BYTES` 1 MB | 413, both when `Content-Length` is over the limit and when a chunked body crosses it mid-read (the second used to answer 400, audit A-SEC-4; fixed in Phase 20) |
| Graph size | ≤ 100 nodes, ≤ 400 edges; acyclic; known tools only | 422 / 400 |
| Run input | ≤ 64 KB JSON | 422 |
| Errors | — | unhandled → `500 {"detail": "Internal server error", "request_id"}`; details only in server logs (the public `/health/*` checks also stopped returning driver errors in Phase 14, audit A-SEC-5) |
| Correlation | `X-Request-ID` | echoed (or generated) on every response, including 500s |
| CORS | `FRONTEND_URL`, `BACKEND_CORS_ORIGINS` | explicit origins, methods and headers |
| Security headers (Phase 27) | — | every API response, including 404/422/500: `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, `Permissions-Policy`, `Cache-Control: no-store`; HSTS when cookies are secure (production). The dev-only `/docs` keeps its CDN assets |
| Request concurrency (Phase 27) | `MAX_CONCURRENT_REQUESTS` (0 = pool size, 30) | at most that many HTTP requests in flight; the rest wait in the event loop; after 10 s, `503` + `Retry-After: 1`. Prevents the thread-pool/connection-pool deadlock below |
| Access-token lifetime (Phase 27) | `JWT_EXPIRES_MINUTES` 15 | production refuses more than 60 (tokens cannot be revoked before they expire) and `SESSION_DAYS` outside 1–90; development logs a warning above 60 |

### Web app Content-Security-Policy (Phase 27)

The SPA's policy is computed from `VITE_API_BASE_URL` at build time
([apps/web/csp.mjs](../apps/web/csp.mjs)):

```
default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:;
font-src 'self' data:; connect-src 'self' <api origin> <ws(s) api origin>; worker-src 'self' blob:;
object-src 'none'; frame-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'
```

- No `unsafe-inline`, no `unsafe-eval`, no third-party origins. Fonts are
  bundled. React applies inline styles through the CSSOM, which `style-src`
  does not restrict.
- Delivered twice: as a `<meta>` tag injected into the built `index.html`
  (works on any static host), and as an HTTP header by `vite preview`, with
  `frame-ancestors` and the other headers. `vercel.json` sends the static
  headers (`frame-ancestors`, `nosniff`, `X-Frame-Options`, HSTS, ...).
- The dev server needs inline scripts for hot reload, so it is not covered.
  The browser suite runs against the **production build** under the policy,
  and `e2e/security.spec.ts` fails on any violation across the canvas, a
  live WebSocket run and every analysis page. A negative control confirmed
  that the watcher catches script, style and connect violations.

### Burst deadlock (found and fixed in Phase 27)

The concurrent authorization test (480 foreign requests while the owner
edits) made the API **stop answering** instead of answering 404.

- **Cause.** Sync dependencies and routes run on AnyIO's 40 threads but
  share 30 database connections. In a burst, every thread blocked waiting for
  a connection, while the requests holding connections needed a thread to
  finish and release them. Nothing moved until the 30 s pool timeout, and
  then every waiting request failed with a 500.
- **Fix.** `ConcurrencyLimitMiddleware` admits at most as many requests as
  the pool has connections. Others wait in the event loop, holding no thread
  and no connection.
- **Tests.**
  - `tests/test_concurrency_limit.py` reproduces the deadlock at small scale
    with the real pool: it failed before the fix and passes after it;
  - the E2E test completes all 480 requests in about 2.6 s.

**Rate-limiter details:**

- **Failure policy per scope** (`RATE_LIMIT_FAIL_CLOSED_SCOPES`, default
  `auth,refresh`).
  - When Redis is unreachable, sign-up, sign-in and refresh are **refused
    with 503** and `Retry-After`, so an outage is not an unlimited
    password-guessing window.
  - Run creation, replay and evals **fail open** with a warning: run admission
    has its own Postgres back-pressure, and evals are bounded per run.
  - Both behaviours are tested.
- **Client IPs.** `X-Forwarded-For` is ignored unless
  `TRUST_PROXY_HEADERS=true`. Then the client is the entry
  `TRUSTED_PROXY_HOPS` places from the **right**: entries further left were
  supplied by the client. Before Phase 20 the left-most, spoofable entry was
  trusted (audit A-SEC-3).
- **Development ports** are published on `127.0.0.1` only. The data stores
  have no passwords in development, so they must not be reachable from the
  LAN (A-SEC-10).

## Secret handling: redaction, trace allowlist, logs (Phase 20)

- **Structured redaction (worker).**
  - Before a trace event is published, values under sensitive keys are
    replaced, and secret-shaped substrings are masked anywhere: provider keys,
    AWS keys, bearer tokens, JWTs, PEM keys and, new in Phase 20, passwords
    inside URLs.
  - Token *counts* are not treated as secrets (A-SEC-8).
- **Allowlisted trace fields.**
  - `infra/trace_fields.json` classifies every metadata key the engine emits:
    56 shown to owners, 2 reduced to an opaque id, the rest internal.
  - The API (`app/core/trace_fields.py`, pinned to that file by a test) serves
    tenants only the allowlisted keys, over REST and WebSocket.
  - Worker ids (`host:pid:random`) are cut to their random suffix in traces
    and in the checkpoint view.
  - Admins see the full metadata of their own runs.
  - The worker test session **fails** if the engine emits a key the file does
    not classify, so a new key needs a deliberate decision rather than
    silently leaking or disappearing (checked by removing a key: exit 1).
- **Safe logging.**
  - API and worker install a log-record factory that scrubs the message,
    every string argument and the formatted traceback: API keys, bearer
    tokens, JWTs, PEM keys, URL passwords, the refresh-cookie value.
  - URLs keep their host and user, so errors stay diagnosable.
  - Argument tuples are preserved, because uvicorn's access formatter unpacks
    them (tested).

## LLM and tool safety

- **Explicit allowlist.** Only registered tools run (calculator, mock_search,
  and two local demo side-effect tools). There are no shell, filesystem,
  network or code-execution tools. Unknown tool names are rejected at save
  time (API) and again at run time (worker).
- **The model never chooses tools or permissions.** Tool nodes are fixed in the
  graph. Model output can only fill *inputs*, through `{{field}}` templates;
  these are dotted lookups, never evaluated.
- **Inputs from models are bounded and validated.** Rendered tool inputs are
  capped at 16 KB, then validated against the tool's Pydantic schema
  (lengths, enums, email pattern). The calculator parses an AST; it doesn't
  call `eval`.
- **Side effects** pass through the receipt guard
  ([tool-idempotency.md](tool-idempotency.md)). Uncertain outcomes stop for
  **human reconciliation**; they are never retried blindly.
- **Secrets never reach providers.** Before any model call, secret-shaped
  strings are masked in every message: API keys (`sk-…`), AWS keys, bearer
  tokens, JWTs and PEM private keys. Templates cannot reach environment
  variables.
- **Trace redaction.** Trace metadata values under sensitive keys (`password`,
  `token`, `api_key`, `authorization`, …) and secret-shaped substrings are
  masked before traces are broadcast or stored. Step checkpoints keep raw
  inputs, which correct recovery needs; they sit behind the same ownership
  checks as the run.
- **Provider credentials** are read from environment variables in the worker
  only; the API and frontend never see them.
- **Connectors (Phase 25)** add tools named `<connection>__<operation>` from
  an operator-owned file:
  - credentials come from environment variables;
  - egress is limited to `INTEGRATION_ALLOWED_HOSTS` (https outside
    loopback, no redirects);
  - a connection can be limited to some accounts (`allowed_owners`), and the
    worker re-checks that before every call;
  - plugins (`STAGEHAND_PLUGINS`) are fully trusted operator code.
  - See [integrations.md](integrations.md#authentication-boundaries).
- **Inbound webhooks (Phase 25)** are authenticated by HMAC signature only:
  - no stored secret;
  - a 300 s timestamp tolerance;
  - one run per event id;
  - identical 401 answers for every refusal;
  - disabled in production until `WEBHOOK_SIGNING_KEY` is set.

## Dependency review (2026-12-01)

Tools: `pip-audit` (run from a separate scratch venv) against the exact
installed versions, and `npm audit --omit=dev`.

| Package | Found | Action |
|---|---|---|
| PyJWT 2.13.0 (API) | 5 advisories | upgraded to ≥ 2.15; minimum pinned in `pyproject.toml` |
| urllib3 2.7.0, certifi, anyio, pydantic-settings | advisories | upgraded; pydantic-settings minimum pinned |
| react-router-dom 6.30 | 2 moderate (open redirect, SSR hydration) | upgraded to 7.18.7. Type-check and build verified; no browser tests exist yet |

After the upgrades, both Python environments and the web production
dependencies report no known vulnerabilities.

### Dependency review (2026-12-03, Phase 63)

| Scope | Tool | Result |
|---|---|---|
| API Python environment (53 packages, exact installed versions) | `pip-audit 2.10.1` from a separate scratch venv, `-r <pip freeze> --no-deps` | No known vulnerabilities |
| Worker Python environment (30 packages) | same | No known vulnerabilities |
| Web production dependencies | `npm audit --omit=dev` | 0 vulnerabilities |
| Web development tooling | `npm audit` | **8 before** (2 critical, 3 high, 3 moderate), **0 after** |

The development advisories were in Vitest 2.1.9 (tinypool, `@vitest/mocker`,
the UI server), the Vite 5.4.21 dev server (path traversal, `server.fs`
bypasses, launch-editor on Windows, its esbuild dev server) and Playwright
1.52 (browser downloads not verified). None of this code ships in the built
site, but the dev server and test runner run on developer machines and in CI.

Upgrades:

| Package | From | To | Notes |
|---|---|---|---|
| vite | 5.4.21 | 7.3.8 | Needs Node 20.19+ or 22.12+. CI uses Node 20 (latest 20.x). Check the Vercel project's Node.js version (see the upgrade runbook). `@vitejs/plugin-react` 4.7 supports Vite 7. |
| vitest | 2.1.9 | 4.1.12 | 4.1.12 is the first version without the mocker and tinypool advisories (3.2.7 still has both) |
| @playwright/test | 1.52.0 | 1.65.2 | Locally the installed Google Chrome is used, so no browser download was needed |
| @types/node | 20.17.10 | ^20.19.0 | Vite 7 peer range |

- **Lockfile repair.** npm 10.9.2 crashed while resolving Vitest 4's
  optional peers (`Cannot read properties of null (reading 'edgesOut')`).
  The lockfile was produced with npm 11.21.3 through `npx`; the global npm
  was not changed. The lockfile format is still v3. Only the build and test
  tool packages changed; production packages kept their locked versions.
- **Verified after the upgrade:** `tsc` for the app and the e2e specs, 89
  unit tests, and `vite build` (1.6 s). The browser suite runs in Phase 64
  and 66.

#### Found while upgrading: two CSP defects (fixed)

- **A relative API base broke the build.** `csp.mjs` called
  `new URL(VITE_API_BASE_URL)`, which throws for `/api`, the same-origin
  Vercel rewrite chosen in Phase 61. Relative bases now add nothing (they are
  `'self'`). `VITE_WS_BASE_URL` and `VITE_UPLOAD_BASE_URL` add their origins
  to `connect-src`.
- **Audio previews were blocked in production builds.** `media-src 'self'`
  does not match the `blob:` URLs the Files page plays audio from. It is now
  `media-src 'self' blob:`.
- Tests: `apps/web/src/lib/csp.test.ts` (they fail on the old module). A
  build with `VITE_API_BASE_URL=/api VITE_WS_BASE_URL=wss://api.example.org`
  emits `connect-src 'self' https://api.example.org wss://api.example.org`.

#### Container packaging (not rebuilt tonight)

- Both images run as a non-root user. `.env` and tests are excluded from the
  build context.
- **Technical debt.** `pip install .` resolves from `pyproject.toml` ranges
  at build time, so an image can contain newer versions than the audited
  venvs. Base images (`python:3.12-slim`, `debian:bookworm-slim`) are tags,
  not digests. whisper.cpp is cloned by tag (`v1.9.5`), not by commit.
- No image was rebuilt: the shared Docker VM has 2.9 GB and earlier builds
  coincided with OOM kills ([clickhouse-stability.md](clickhouse-stability.md)).
  To audit an image after building it on the deployment host:

  ```bash
  docker compose -f docker-compose.yml -f docker-compose.cloud.yml build api   # then worker, one at a time
  docker compose -f docker-compose.yml -f docker-compose.cloud.yml run --rm --no-deps api pip freeze > api-image.txt
  pip-audit -r api-image.txt --no-deps --disable-pip    # from any venv with pip-audit
  ```

## Public access (Phase 61)

### Who can sign up

| `SIGNUP_MODE` | Behaviour |
|---|---|
| `open` (default, local development) | anyone can register |
| `invite` (the cloud profile) | `POST /auth/signup` needs an `invite_code` from `SIGNUP_INVITE_CODES` (comma-separated, compared in constant time); otherwise 403 |
| `closed` | 403 for everyone; accounts are created by an operator |

- `MAX_USERS` (0 = no limit) refuses new accounts once the user count reaches
  it, in every mode. The cloud profile uses 50.
- The setting is validated at start: `invite` with no codes is refused.
- `scripts/cloud/check_env.sh` refuses `SIGNUP_MODE=open` for a public host.
- The web app shows the invite field when `VITE_SIGNUP_INVITE=true`, or after
  the API answers 403 asking for an invite code.
- Tests: `test_signup_modes_restrict_who_can_register` (apps/api/tests/test_auth.py).

### Vercel web app and API on another host

The browser only talks to **one origin** for cookie-bearing requests:

```text
browser ──> https://stagehand-omega.vercel.app/api/*  ──(Vercel rewrite)──> https://API_HOST/*
browser ──> wss://API_HOST/ws/runs/{id}                (token in the subprotocol, no cookie)
browser ──> https://API_HOST/artifacts                 (optional VITE_UPLOAD_BASE_URL, bearer token, no cookie)
```

- **Refresh cookie.** It is first-party to the Vercel origin, so
  `SameSite=lax` keeps working and no third-party cookie is needed. Its path
  follows the proxy prefix: `COOKIE_PATH=/api/auth` (validated: absolute and
  ending in `/auth`). Test:
  `test_refresh_cookie_path_follows_a_same_origin_proxy_prefix`.
- **Origin check.** Cookie-authenticated routes (`/auth/refresh`,
  `/auth/logout`) refuse an `Origin` outside `BACKEND_CORS_ORIGINS`, and
  refresh also needs the session's CSRF token. `BACKEND_CORS_ORIGINS` must
  contain the Vercel origin exactly (`https://stagehand-omega.vercel.app`).
- **WebSockets** cannot be proxied through a Vercel rewrite (not documented
  as supported), so they go directly to the API host. They authenticate with
  the short-lived access token in `Sec-WebSocket-Protocol` and never read
  cookies, so a page on another site cannot open an authenticated socket
  without the token.
- **Uploads.** The rewrite's body limit and timeout are not documented for
  external destinations. If a preview shows uploads failing through `/api`,
  set `VITE_UPLOAD_BASE_URL=https://API_HOST`; uploads then use the bearer
  token directly (CORS allows the Vercel origin; no cookie involved).
- **To verify on a preview deployment before switching production**
  (none of this has been tested against Vercel):
  `Set-Cookie` is forwarded by the rewrite; refresh works after a reload;
  a 20 MB upload; a run longer than 2 minutes over WebSocket.

### Housekeeping

- Sessions that expired more than 7 days ago are deleted by the API's
  15-minute maintenance pass. Their refresh tokens go with them (`ON DELETE
  CASCADE`). Test:
  `test_maintenance_purges_long_expired_sessions_and_their_refresh_tokens`.

### Remaining public risks (Phase 61)

- Invite codes are shared secrets, not per-person tokens: anyone holding a
  code can register until `MAX_USERS` is reached. Rotate codes by editing the
  environment and restarting the API.
- No CAPTCHA or email verification. Abuse is bounded by invite codes,
  `MAX_USERS`, per-IP rate limits on auth, and per-user daily quotas
  ([quotas.md](quotas.md)).
- Per-IP rate limits depend on `TRUST_PROXY_HEADERS`. Behind Caddy the
  profile trusts exactly one hop. Requests that reach the API through the
  Vercel rewrite arrive from Vercel's addresses, so the client IP is whatever
  Vercel forwards in `X-Forwarded-For`, and this was not verified.
- The API host is public (WebSockets and optional uploads need it). Every
  route there has the same authentication as through the rewrite.

## Production start-up guard (Phase 82)

With `APP_ENV=production`, the API (`app/core/production_guard.py`, run in
the application lifespan) and the worker (`worker/production_guard.py`, run
first in `worker.main`) refuse to start when a setting is meant for
development only or is unsafe. The error lists every problem by setting name
and never prints a value. Outside production nothing is checked, so local
development and the browser suite keep their conveniences.

| Refused in production | API | Worker |
|---|---|---|
| `BYOK_ALLOW_LOOPBACK_ENDPOINTS=true` (users could point a personal provider at the server's own services) | yes | yes |
| `COOKIE_SECURE=false`; a non-https `FRONTEND_URL`; `*` or `http://` in `BACKEND_CORS_ORIGINS` | yes | |
| The dev or browser-suite JWT secret, or a low-entropy one (`xxxx…` passes a length check) | yes | |
| An empty or default Postgres password; an empty or default ClickHouse password while ClickHouse is on | yes | yes |
| A credential key that is not 32 base64 bytes or does not look random | public key | private and previous keys |
| A short or low-entropy `WEBHOOK_SIGNING_KEY` or `METRICS_TOKEN`; a live Stripe key | yes | |
| `MODEL_PROVIDER` that resolves to the mock (`mock`, or `auto` without a platform key) unless `ALLOW_MOCK_INFERENCE=true` | | yes |

Logged as warnings: Redis without a password (the free-tier profile keeps it
on the private Docker network bound to 127.0.0.1), open sign-up, a platform
OpenAI/Anthropic key on the API, and `OLLAMA_BASE_URL` over plain http to a
public host.

**Trust boundary.** Endpoints the operator configures (`OLLAMA_BASE_URL`,
the database, Redis, ClickHouse) may be private addresses: they are the
deployment's own services. Endpoints a user saves with a personal key are
untrusted and keep every check in `provider_credentials.py` and the worker's
connect-time check (no private, link-local, metadata or plain-http
addresses). The only switch that loosened them is refused in production. A
single-operator self-host reaches its own model server through
`OLLAMA_BASE_URL`, not through a user credential.

`scripts/cloud/check_env.sh` checks the same things in a `.env` file before
`docker compose up`; the guard is the backstop if a value changes later.
Tests: `apps/api/tests/test_production_guard.py`,
`apps/worker/tests/test_production_guard.py`.

## Remaining risks before a public deployment

- **XSS is still decisive, but harder.** The access token is in memory and
  the refresh token is HttpOnly, so XSS cannot steal a long-lived
  credential. Script running in the page could still act as the user.
  - Since Phase 27 a strict CSP (no inline script, no eval, no foreign
    origins) blocks the usual injection paths.
  - It is validated against the production build locally, **not against a
    real deployment**. The Vercel headers in `vercel.json` are untested.
- **Revocation latency for open WebSockets** is up to 30 s.
- **Sessions are not bound** to IP or device (deliberately: mobile networks
  change IPs). A stolen refresh cookie works until it is used twice, which
  revokes the session, or until the session expires.
- **No MFA, email verification, password reset or lockout** beyond per-IP
  rate limits.
- **Admin is a single role**, granted by shell access. There are no audit
  logs of admin actions and no finer permissions.
- **The rate limiter** is fixed-window with no global abuse detection.
  Non-auth scopes still fail open.
- **No per-user cap** on stored workflows or traces (only on active runs).
- **Expired sessions (resolved in Phase 61):** purged 7 days after expiry,
  with their refresh tokens.
- **Local configuration (resolved in Phase 27).** The local `.env` set
  `JWT_EXPIRES_MINUTES=1440`, from before refresh sessions existed.
  - It was changed to 15, with a comment. Nothing else in `.env` was
    changed.
  - Production now refuses values above 60.
- The hosted-demo mode's in-API executor shares the API process.
- Secret scrubbing is pattern-based and can miss novel secret formats.
- **Plugins are trusted, in-process code and are NOT sandboxed.**
  - A plugin listed in `STAGEHAND_PLUGINS` runs with the worker's full
    privileges: environment, database credentials and network.
  - Phase 27 bounded *registration*, not execution:
    - module names only;
    - registration is sealed after `register(api)` returns;
    - no replacing built-in or already registered tools, providers or
      connectors;
    - every load is logged with the file it was imported from.
  - Install only code you would deploy yourself.
- **Connectors.** Outbound HTTP is limited to `INTEGRATION_ALLOWED_HOSTS`
  with https, no redirects and a 1 MB response limit.
  - Since Phase 27, every request also resolves the hostname once, validates
    every address and connects to the validated one
    ([netpolicy.py](../apps/worker/worker/integrations/netpolicy.py)):
    - cloud metadata endpoints, link-local, multicast, unspecified and
      reserved addresses are always refused;
    - loopback is allowed only for loopback hostnames;
    - private ranges are allowed only inside
      `INTEGRATION_ALLOWED_PRIVATE_CIDRS`;
    - redirects are refused, not followed.
  - DNS rebinding is tested with a resolver that answers `127.0.0.1` for a
    public name; the local server receives nothing.
  - Remaining gaps:
    - the policy covers the connector HTTP client (connectors and the
      example OpenAI-compatible plugin). A plugin that opens its own sockets
      is not covered (see plugins above);
    - model providers (Ollama, OpenAI, Anthropic) are configured by the
      operator and are not subject to it;
    - a connector's target can still receive any data a workflow passes to
      it.
- **Webhook senders** are authenticated per endpoint (HMAC, replay window,
  one run per event id). Endpoints are not rate-limited separately from run
  admission, and the secret is shown once with no second factor.
- **Lookup-safe connectors** rely on the target enforcing request deadlines
  and on clocks agreeing within `INTEGRATION_CLOCK_SKEW_MS`.
- No independent penetration test. All security testing so far is the
  project's own automated tests and reviews.
