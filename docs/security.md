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
| Refresh token | **HttpOnly** cookie `stagehand_refresh`, `Path=/auth`, `SameSite=lax` (configurable), `Secure` in production | rotated on every use | stored server-side only as SHA-256 |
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

## Remaining risks before a public deployment

- **XSS is still decisive.** The access token is in memory and the refresh
  token is HttpOnly, so XSS can no longer *steal* a long-lived credential.
  But script running in the page can still act as the user while the page is
  open, and can read the CSRF token. **There is still no
  Content-Security-Policy header** (open after the Phase 26 release review).
  It belongs in the hosting layer, for example Vercel `headers`, and it can
  only be validated against a real deployment.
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
- **Expired sessions and used refresh tokens are not purged.** They are small
  rows, but need a periodic cleanup before long-running use.
- **Local configuration.** The local `.env` used during development sets
  `JWT_EXPIRES_MINUTES=1440`, which overrides the 15-minute default; the
  example file now uses 15.
- The hosted-demo mode's in-API executor shares the API process.
- Secret scrubbing is pattern-based and can miss novel secret formats.
- **Plugins** (`STAGEHAND_PLUGINS`) are operator-installed Python code that
  runs with the worker's full privileges. There is no sandbox. Install only
  code you would deploy yourself.
- **Connectors.** Outbound HTTP is limited to `INTEGRATION_ALLOWED_HOSTS`
  with https, no redirects and a 1 MB response limit. However:
  - the allowlist is by hostname, so DNS rebinding to an internal address
    is not prevented;
  - a connector's target can still receive any data a workflow passes to it.
- **Webhook senders** are authenticated per endpoint (HMAC, replay window,
  one run per event id). Endpoints are not rate-limited separately from run
  admission, and the secret is shown once with no second factor.
- **Lookup-safe connectors** rely on the target enforcing request deadlines
  and on clocks agreeing within `INTEGRATION_CLOCK_SKEW_MS`.
- No independent penetration test.
