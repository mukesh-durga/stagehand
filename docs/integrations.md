# Integrations: connectors, providers, webhooks (Phase 25)

How Stagehand talks to external systems, and how to add a new system or a new
model provider **without changing the execution engine**.

> **What exists.** The connectors here (`helpdesk@1`, `docstore@1`,
> `knowledge@1`) talk to **local mock systems** that ship with the repo
> (`apps/worker/demos/mock_enterprise/`). They are examples of the contract. They
> are not integrations with any commercial ticketing, document or search
> product, and none is claimed.
>
> The one real external API exercised is the OpenAI-compatible chat API, via
> the example provider plugin. It was tested against local Ollama.

## Concepts

| Term | What it is | Who defines it |
|---|---|---|
| **Connector** | A Python class that knows one system's API, e.g. `helpdesk@1`. Versioned: `system@major`. | Developer (code) |
| **Connection** | One configured instance of a connector: base URL, credentials, options, limits. | Operator (`INTEGRATIONS_FILE`) |
| **Connector tool** | One operation of one connection, registered as a normal tool named `<connection>__<operation>`, e.g. `acme_desk__create_ticket`. | Derived |
| **Provider** | A model backend (`ModelProvider`), selected by `MODEL_PROVIDER`. | Developer; plugins register more |
| **Plugin** | A module in `STAGEHAND_PLUGINS` with `register(api)`. It can add connectors, providers and tools. | Operator installs; developer writes |

Connector tools are ordinary tools. The engine, the receipt guard, the retry
layer, the agent allowlist, budgets and traces treat them exactly like built-in
tools.

This phase changed the engine once, generically:

- **Attempt deadlines** in the receipt guard ([below](#deadlines-and-why-lookups-wait-a-tl-7));
- **An account check** in `run_tool_call` ([Authentication boundaries](#authentication-boundaries)).

Adding a connector or a provider needs no engine change.

```mermaid
flowchart LR
  F[INTEGRATIONS_FILE] -->|worker start: validate| L[loader]
  P[STAGEHAND_PLUGINS] -->|register| L
  L --> R[(tool registry)]
  R -->|acme_desk__create_ticket ...| E[engine: tool node / agent loop]
  E --> G[receipt guard + RetryManager]
  G --> C[Connector] --> H[HttpClient: auth, deadline, idempotency key] --> X[(external system)]
  F -->|export_catalog --integrations| K[deployment catalog] -->|TOOL_CATALOG_EXTRA| A[API: save-time validation, /tools]
```

## Contracts (versioned)

| Contract | Version string | Checked by |
|---|---|---|
| Connector | `stagehand.connector/v1` (`Connector.contract`) | `validate_connector` at registration; `contract_testing` |
| Tool | name, schemas, safety class, timeouts | `check_tool_contract` (plugin tools are checked at registration) |
| Provider | `stagehand.provider/v1` (`ModelProvider.contract`) | `check_provider_contract` (one real call) |
| Plugin API | `PluginAPI.version == 1` | plugins may check it |
| Connection file | `"version": 1` | Pydantic, `extra="forbid"` |

**Connector versions.**

- A connection pins a connector's **major** version (`"connector": "helpdesk@1"`).
- A worker without that exact major version refuses to start. It names the
  versions it has.
- A breaking API change ships as `helpdesk@2` beside `helpdesk@1`, so existing
  connections keep working until the operator moves them.

## Safety classes: what every operation must declare

| Declaration | Values | Meaning |
|---|---|---|
| `side_effect` | `False` / `True` | Read-only operations may be retried freely |
| `idempotency` | `natural` (reads), `key`, `none` | `key`: the target deduplicates by our `Idempotency-Key`. `none`: it does not |
| `reconciliation` | `not_needed`, `lookup`, `manual` | How an unknown outcome is resolved |

Rules (enforced at registration):

- A side effect cannot be `natural`.
- `none` must declare `lookup` or `manual`.
- `lookup` needs a lookup method.

What happens after an **ambiguous** failure (timeout, lost response, 5xx):

| Class | Behaviour | Example |
|---|---|---|
| read-only | retried | `acme_kb__search` |
| `key` | retried with the **same** key; the target replays | `acme_desk__create_ticket` |
| `none` + `lookup` | after the previous attempt's deadline, look it up; reuse what's found, else run again | `acme_docs__ingest_document` |
| `none` + `manual` | the run pauses (`needs_reconciliation`) for a person | built-in `mock_send_notification` |

The idempotency key is `stagehand:<run_id>:<node_id>:<call_index>`. It is
stable across retries, worker crashes and duplicate deliveries
([tool-idempotency.md](tool-idempotency.md)).

### Deadlines, and why lookups wait (A-TL-7)

**The race.** A lookup that says "not applied" is only true if no earlier
attempt can still land.

- An earlier attempt can still be on the wire: the engine may have abandoned a
  slow call, or another worker may hold a stale request.
- A lookup at that moment can miss it, and the operation then runs twice.
- This was audit finding A-TL-7.
- `test_without_the_deadline_wait_the_lookup_race_duplicates` reproduces it:
  2 documents.

**The fix.**

- **Every attempt carries a deadline.** It is recorded in the receipt
  (`attempts_json[].deadline_ms`) and sent as `X-Request-Deadline`.
- **The target must not apply a request after its deadline.** It checks on
  receipt and again when applying (`408 deadline_exceeded`).
- **The guard waits before looking up.** It looks up only after the latest
  recorded deadline plus `INTEGRATION_CLOCK_SKEW_MS` (default 1000). Until
  then it raises `InFlightAttemptError`, a retry with `retry_after`.
- **Result:** `test_lookup_waits_for_an_in_flight_attempt_a_tl_7` gives 1
  document.

**Cost.** A `lookup`-class retry after an ambiguous failure waits up to
timeout + skew: about 3 s with a 2 s timeout.

**Requirement on targets.** A `lookup` connector is only safe against a target
that enforces deadlines. Clocks must agree within the skew margin.

### Timeouts and retries

- **Per connection:** `timeout_ms` (the request deadline), `connect_timeout_ms`
  and `max_retries` (0–5).
- **Timeout headroom.** The engine's thread timeout is `timeout_ms + 1000`. So
  the HTTP client normally times out first and classifies the failure itself,
  rather than the engine abandoning the thread.
- **One retry layer.** The HTTP client never retries. The engine's
  `RetryManager` does, honouring `Retry-After`, the per-run retry budget, and
  cancellation (reads only; a side effect in flight runs to its deadline).

### Typed errors

`worker/integrations/errors.py`. Each error subclasses the tool error class
that tells the engine what to do:

| HTTP / transport outcome | Error | Applied? | Engine |
|---|---|---|---|
| connect refused / DNS / TLS | `IntegrationUnavailableError` | no | retry |
| 503 (by contract: before applying) | `IntegrationUnavailableError` | no | retry |
| 429 | `IntegrationRateLimitedError` (`retry_after_s`) | no | retry after |
| 408 `deadline_exceeded` | `IntegrationDeadlineError` | no | retry, new deadline |
| 401 / 403 | `IntegrationAuthError` | no | permanent |
| 400 / 404 / 409 / 422 | `IntegrationRejectedError` (`NotFound`) | no | permanent |
| timeout or connection lost after sending | `IntegrationTimeoutError` | unknown | by safety class |
| 500 / 502 / 504 | `IntegrationServerError` | unknown | by safety class |
| 2xx with a non-JSON body | `IntegrationProtocolError` | unknown | by safety class |

Each of these is exercised against the live mock server, and each test checks
the target's real state: the lost and slow responses *were* applied; the 500
was *not*.

## Configuration

`INTEGRATIONS_FILE` (worker), validated at start-up. A bad file stops the
worker with the reason. Example: [`infra/integrations/example.json`](../infra/integrations/example.json).

```json
{
  "version": 1,
  "connections": [{
    "name": "acme_desk",
    "connector": "helpdesk@1",
    "base_url": "http://127.0.0.1:8090/acme/helpdesk",
    "auth": {"type": "bearer", "token_env": "ACME_HELPDESK_TOKEN"},
    "timeout_ms": 3000, "connect_timeout_ms": 2000, "max_retries": 2,
    "allowed_owners": null,
    "options": {"priority_map": {"low": "P4", "medium": "P3", "high": "P2", "critical": "P1"},
                "queue": "ACME-SUP", "default_tags": ["acme"]}
  }]
}
```

**What is validated:**

- **Connection names:** lowercase, with no `__`.
- **The connector:** must be installed at that major version.
- **`options`:** checked against the connector's own Pydantic model
  (`extra="forbid"`).
- **The secret:** the named environment variable must be set.
- **The base URL:**
  - http(s) only, with no credentials, query or fragment;
  - the host must be in `INTEGRATION_ALLOWED_HOSTS` (default
    `127.0.0.1,localhost,::1`);
  - plain http only to loopback.
- **Each request (Phase 27):** the host is resolved once and every address
  is checked before connecting; the client then connects to that checked
  address (no second lookup), so DNS rebinding cannot redirect it.
  - Never allowed: cloud metadata, link-local, multicast and reserved
    addresses.
  - Loopback: only for `localhost`, `127.0.0.1` and `::1`.
  - Private ranges: only inside `INTEGRATION_ALLOWED_PRIVATE_CIDRS` (for
    example `10.20.0.0/16` for an internal service, or the Docker network
    for `host.docker.internal`).
  - Redirects: refused (`IntegrationRejectedError`), never followed.
  - A refused destination raises `IntegrationEgressError` before anything
    is sent. It is permanent and is not retried.
- **Names:** unique, with no collision with existing tools.
- **All or nothing:** every connection is validated before any is registered.

**Workflows may use connector tools only if the API knows them.**

```bash
cd apps/worker
.venv/bin/python -m worker.tools.export_catalog --integrations ../../infra/integrations/example.json \
    --out /srv/stagehand/deployment_tools.json
# API: TOOL_CATALOG_EXTRA=/srv/stagehand/deployment_tools.json
```

The exported catalog has names, descriptions, schemas, safety classes and
`allowed_owners`. It has no URLs and no secrets. `GET /tools` hides
`allowed_owners` and lists only the tools the caller may use.

## Authentication boundaries

| Boundary | Mechanism | Verified by |
|---|---|---|
| Secrets never reach workflows, models or traces | tokens come from env vars named in operator config; tool inputs cannot carry auth; `HttpClient.__repr__` and errors omit the secret | `test_secrets_never_appear_in_reprs_or_errors`; catalog test |
| A model cannot choose a system | agents only call tools in their save-time `allowedTools`; another customer's connection is rejected before any request | `test_agent_allowlist_bounds_which_customer_system_a_model_can_reach` |
| A connection can be limited to some accounts | `allowed_owners` (user ids): hidden from others in `/tools`, refused at save, **and** refused by the worker before every call (authoritative; also covers workflows saved earlier) | `test_connection_restricted_to_other_accounts_is_invisible_and_refused` (API), `test_a_connection_restricted_to_one_account_is_refused_for_others` (worker) |
| Egress is bounded | host allowlist; https outside loopback; no redirects; 1 MB response limit | config tests |
| A wrong/rotated credential fails safely | 401/403 are permanent, not retried, receipt `failed` (definitely not applied) | `test_auth_failure_is_permanent_and_not_retried` |
| Inbound calls are authenticated | webhook HMAC signatures (below) | `tests/test_webhooks.py` |

**Default scope.** Without `allowed_owners`, a connection is available to every
account of the deployment. One deployment per organisation is the default trust
model. Host several customers in one deployment only with `allowed_owners` set
on every connection.

## Inbound webhooks

**Why.** Enterprise systems push events: a new ticket, a new document. A
signed webhook lets them start a workflow without holding a Stagehand user
token.

| | |
|---|---|
| Enable / rotate | `POST /workflows/{id}/webhook` (owner) → `{url_path, secret}`; the secret is shown only here |
| Status / disable | `GET` / `DELETE /workflows/{id}/webhook` |
| Deliver | `POST /hooks/{endpoint_id}` with `X-Stagehand-Event-Id`, `X-Stagehand-Timestamp`, `X-Stagehand-Signature: v1=<hex HMAC-SHA256(secret, "<ts>.<raw body>")>`; JSON-object body → run input |
| Response | `202 {run_id, duplicate: false}`; the same event again → `200 {run_id, duplicate: true}` |
| Refusals | `401` (unknown endpoint / bad signature / stale timestamp / no event id, all identical); `400` not a JSON object; `413` > `WEBHOOK_MAX_BODY_BYTES` (64 KB); `429` + `Retry-After` when admission is full (not recorded, so the retry works); `503` when disabled |

**Secrets at rest: none.** The secret is
`HMAC(WEBHOOK_SIGNING_KEY, "<endpoint id>:<nonce>")`, and rotating replaces the
nonce. In production, webhooks are disabled until `WEBHOOK_SIGNING_KEY` is
set. Development derives a key from `JWT_SECRET_KEY`.

**Exactly one run per event.**

- The delivery row (unique per endpoint and event id) commits in the **same
  transaction** as the run.
- A concurrent duplicate hits the unique constraint and returns the winner's
  run.
- Replays older than `WEBHOOK_TOLERANCE_SECONDS` (300) are refused.

**Not built: outbound webhooks** (notifying an external system when a run
ends). Polling `/runs/{id}` and the WebSocket cover it locally, so there is no
justification yet.

## Adding a connector (no engine changes)

1. **Write the class**, in a plugin module:

   ```python
   from pydantic import BaseModel, ConfigDict, Field
   from worker.integrations.connector import Call, Connector, Operation
   from worker.tools.base import LenientModel

   class CrmOptions(BaseModel):
       model_config = ConfigDict(extra="forbid")
       pipeline: str = Field(pattern=r"^[a-z-]+$")

   class NoteIn(LenientModel):
       account_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,40}$")
       text: str = Field(min_length=1, max_length=4000)

   class NoteOut(BaseModel):
       note_id: str

   class CrmConnector(Connector):
       system, version = "crm", 1
       options_model = CrmOptions
       operations = (
           Operation("add_note", "Add a note to an account.", NoteIn, NoteOut, handler="add_note",
                     side_effect=True, idempotency="key"),  # the CRM honours Idempotency-Key
       )

       def add_note(self, data: dict, call: Call) -> dict:
           from urllib.parse import quote
           r = self.http.request("POST", f"/v1/accounts/{quote(data['account_id'], safe='')}/notes",
                                 body={"text": data["text"], "pipeline": self.options.pipeline},
                                 idempotency_key=call.idempotency_key, deadline_ms=call.deadline_ms)
           return {"note_id": str(r["id"])}

   def register(api):
       api.connector(CrmConnector)
   ```

2. **Choose the safety class honestly.**
   - **`key`:** only if the target really deduplicates by `Idempotency-Key`.
   - **`lookup`:** only if the target can be searched by the key **and**
     enforces `X-Request-Deadline`.
   - **Otherwise `manual`:** a person resolves unknown outcomes.
   - **Quote path parameters,** and keep paths in code: never take a URL from
     input.

3. **Test it.**
   - Run `validate_connector(CrmConnector)` and `check_tool_contract(tool)`
     (`worker.integrations.contract_testing`).
   - Run behavioural tests against a local fake, like `tests/test_integrations.py`
     does against `demos/mock_enterprise`.
   - Cover at least: 401, 429, 503, a lost response and a slow response, and
     check what the target applied.

4. **Deploy it.**
   - Install the module, then set `STAGEHAND_PLUGINS=mycompany.crm_plugin`.
   - Add a connection with `"connector": "crm@1"`, and export the catalog for
     the API.
   - Restart the workers.

## Adding a model provider (no engine changes)

`worker/integrations/examples/openai_compatible.py` is a complete example. It
works with any OpenAI-compatible `/v1/chat/completions` server.

```bash
STAGEHAND_PLUGINS=worker.integrations.examples.openai_compatible
MODEL_PROVIDER=openai_compatible
OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:11434/v1   # local Ollama
CHEAP_MODEL_NAME=qwen2.5:0.5b
```

A provider must:

- **Subclass `ModelProvider`** and set a unique `kind`. `kind` selects
  concurrency limits and pricing.
- **Implement `generate`.** It must return a `ModelResponse` with
  `model_name`, token counts, `usage_reported` and `cost_source`.
- **Map errors:**
  - retryable → `ModelProviderError`;
  - 429 → `ModelRateLimitError(retry_after_s=…)`;
  - permanent → an error the agent node does not retry, e.g.
    `ModelNotAvailableError`.
- **Price itself.** Register a `pricing(model) -> Price` function.
  Unregistered providers are priced at the most expensive known rate, so a
  budget can't be undercut.
- **Pass `check_provider_contract`.**

`MODEL_PROVIDER` behaviour:

- **No plugins configured:** an unknown name fails when settings load.
- **With plugins:** it fails at worker start if no plugin registered the name.

**Verified:**

- **Fake server.** Request shape, usage, tool calls, and 429/503/500/404/401
  mapping.
- **Real Ollama.** `STAGEHAND_OLLAMA_MODEL=qwen2.5:0.5b pytest
  tests/test_openai_compatible_plugin.py` ran the contract against real local
  Ollama. In one run: 35 input / 3 output tokens, $0 `local_compute`.

## Customer-specific adaptation: end-to-end demo

`apps/worker/demos/enterprise_demo.py` runs real processes: the mock systems,
the API, and a worker. Isolation:

- database `stagehand_demo` (guarded, dropped afterwards);
- Redis DB 11 (flushed);
- random ports;
- mock inference.

Result (`demos/results/enterprise_demo.json`, 2026-12-02):

| Step | Acme | Globex |
|---|---|---|
| Ingest 2 documents (fault: Globex lost response on the first; `lookup` class) | 2 documents | 2 documents (the lost one was found, not re-sent) |
| The same tool-using agent design: search own knowledge base → open ticket | ticket **P2**, queue **ACME-SUP**, tag `acme` | ticket **high**, queue **OPS**, tag `globex` |
| Fault: Acme ticket create loses its response (`key` class) | target log: `applied`, then `replayed`; 1 ticket; 1 retry | — |
| Ticket created inside Acme's helpdesk → signed webhook → triage run | delivery 202; run completed; top passage "Chargebacks" | — |
| Same event redelivered | `duplicate: true`, same run; still 1 run | — |

Only configuration differs between the customers. The engine, the workflow
design and the connector code are the same.

## Limitations

- **Mock targets only.** The connectors are tested against mock systems this
  repo controls, including their deadline and 503 behaviour. Real systems must
  be checked against those contract requirements before a connector declares
  `key` or `lookup`.
- **Plugin code is fully trusted.** Plugins are operator-installed code with
  the worker's privileges. There is no sandbox. Never load a plugin named by a
  workflow or a user.
- **Credentials are environment variables.** There is no rotation without a
  worker restart, and no vault integration.
- **Catalog drift.** The API's view of connector tools is a file exported from
  the same integrations file. If they drift, the worker is authoritative and
  refuses unknown tools at run time.
- **No circuit breaker.** A down target costs each call its retries. Per-run
  retry budgets bound this.
- **Inbound webhooks only.** Payloads are passed to the workflow as-is (≤ 64
  KB), with no schema validation per workflow.
