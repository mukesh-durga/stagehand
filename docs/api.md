# API

Placeholder. The REST and WebSocket API surface is implemented starting in
Milestone 1 (health) and expanded through later milestones.

Planned endpoints (see section 8.3 of `STAGEHAND_PROJECT.md`):

- `GET /health`
- Workflows: `POST/GET/PUT/DELETE /workflows`, versions
- Runs: `POST /workflows/{id}/run`, `GET /runs`, `GET /runs/{id}`, trace, replay, diff
- Evals: `POST/GET /runs/{id}/eval`
- Templates: `GET/POST /templates`, clone
- WebSocket: `WS /ws/runs/{run_id}` (delivery contract: [live-tracing.md](live-tracing.md))
- Trace pages: `GET /runs/{id}/trace?offset=&limit=` (`X-Trace-Total`; see [live-tracing.md](live-tracing.md))

- Tools: `GET /tools` lists built-in tools plus this deployment's connector
  tools (`TOOL_CATALOG_EXTRA`) that the caller may use
  ([integrations.md](integrations.md))
- Webhooks: `GET/POST/DELETE /workflows/{id}/webhook` (owner; `POST` returns
  the secret once), `POST /hooks/{endpoint_id}` (HMAC-signed; `202` new run,
  `200` duplicate event) ([integrations.md](integrations.md#inbound-webhooks))

This document will be filled in as endpoints are built.
