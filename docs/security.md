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
- **Public routes:** `/health*`, `/auth/signup`, `/auth/signin`.
- **Authenticated but not owner-scoped:** `/templates` (a shared catalog;
  cloning creates a workflow owned by the caller), `/tools`, `/ops/queue`,
  `/ops/workers` and the queue/worker sections of `/ops/overview` (global
  counts, stream state and worker ids — audit A-SEC-6; restricted to platform
  admins in Phase 20).

**Regression tests** in `apps/api/tests/test_security.py` cover:

- 16 direct-object-reference probes across every resource type, plus a
  WebSocket probe, all returning 404 with no side effects;
- owner-scoped listings and reset;
- 401 on 11 protected routes.

## Authentication

- **Passwords:** bcrypt; minimum 8 characters, maximum 128.
- **Sign-in timing:** bcrypt also runs for unknown emails, so response time
  doesn't reveal which accounts exist.
- **JWT (HS256):**
  - required claims: `exp`, `iat`, `sub`, `iss=stagehand`;
  - the algorithm list is fixed, so `alg: none` and algorithm-confusion tokens
    are rejected (tested);
  - the user must still exist;
  - lifetime: `JWT_EXPIRES_MINUTES` (1440).
- **Production secrets:** `APP_ENV=production` refuses to start unless
  `JWT_SECRET_KEY` is set, at least 32 characters, and not the dev default.
- **Not implemented:** refresh tokens, token revocation, MFA, email
  verification.

## API hardening

| Control | Setting | Behavior |
|---|---|---|
| Auth rate limit | `AUTH_RATE_LIMIT_PER_MINUTE` 10 | per client IP (before Phase 14 any `Authorization` header — even a random one — switched to a per-header bucket, so the limit was bypassable; audit A-SEC-1); 429 + `Retry-After` |
| Run / replay rate limit | `RUN_RATE_LIMIT_PER_MINUTE` 60 | per token |
| Eval rate limit (judge calls are expensive) | `EVAL_RATE_LIMIT_PER_MINUTE` 30 | per token |
| Queue admission | `MAX_INFLIGHT_RUNS`, `..._PER_WORKFLOW`, `..._PER_USER` 100 | atomic; 429 with scope |
| Body size | `MAX_REQUEST_BYTES` 1 MB | 413 when `Content-Length` is over the limit; chunked bodies are cut off at the limit but answered 400 (audit A-SEC-4) |
| Graph size | ≤ 100 nodes, ≤ 400 edges; acyclic; known tools only | 422 / 400 |
| Run input | ≤ 64 KB JSON | 422 |
| Errors | — | unhandled → `500 {"detail": "Internal server error", "request_id"}`; details only in server logs (the public `/health/*` checks also stopped returning driver errors in Phase 14, audit A-SEC-5) |
| Correlation | `X-Request-ID` | echoed (or generated) on every response, including 500s |
| CORS | `FRONTEND_URL`, `BACKEND_CORS_ORIGINS` | explicit origins, methods and headers |

**Rate-limiter details:**

- **Fail-open.** If Redis is unreachable, the limiter allows requests and logs
  a warning (availability over strictness, tested).
- **Client IPs.** `X-Forwarded-For` is ignored unless
  `TRUST_PROXY_HEADERS=true`. It is client-controlled, so trust it only behind
  a proxy that sets it.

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

- No refresh-token rotation or revocation. A stolen JWT stays valid until it
  expires.
- The rate limiter is fixed-window and per process-visible Redis. It fails
  open, and there is no global abuse detection.
- No per-user cap on stored workflows or traces (only on active runs).
- `/ops/queue` exposes aggregate queue counts to any authenticated user.
- No CSRF exposure: the API uses bearer tokens, not cookies. The frontend
  still stores the JWT in `localStorage`, so an XSS bug would expose it.
- The hosted-demo mode's in-API executor shares the API process.
- Secret scrubbing is pattern-based and can miss novel secret formats.
- No independent penetration test.
