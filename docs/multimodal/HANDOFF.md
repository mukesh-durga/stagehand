# Multimodal extension: handoff

Resume point for the multimodal runtime extension (Phases 39–51), started
2026-12-02 from `enhancement-iii` @ `68ca3eb` (50 commits on `main` @ 591f9d1).
Read this first after a context compaction. Do not restart completed work.

Rules: zero paid services; preserve Ollama and all providers; keep text-only
workflows working; never claim a capability that was not run for real; do not
touch Veylattice, Onboard.dev or shared containers; do not restart Docker or
Colima; local commits only, ending with
`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Audit findings (Phase 39 start)

- No multimodal code existed: no artifacts, uploads, images, PDFs, audio or
  embeddings anywhere in `apps/api`, `apps/worker` or `apps/web`.
- `nomic-embed-text` was installed in Ollama but unused.
- Provider abstraction: `worker/ai/providers/base.py` (`ModelProvider.generate`
  with string message content). Ollama provider speaks `/api/chat` with
  stdlib HTTP, abortable sockets, `format` for structured output, `tools`.
- Ollama `/api/show` reports `capabilities` (e.g. `completion`, `tools`,
  `vision`, `embedding`), context length and quantization per model.
- Concurrency: `worker/ai/limits.py` `provider_slot(kind, timeout)`.
- Routing: `worker/ai/routing/__init__.py` `choose()` chooses cheap/strong for
  adaptive agent steps; route key `workflow:version:node`.
- Trace: `TraceEmitter.emit(event_type, status, ...)` accepts any event type.
- Worker liveness: Redis TTL keys `stagehand:workers:<id>`; the API reads them.
- Tenancy: `workflows.owner_id`; runs belong to workflows.
- Stagehand Postgres is `postgres:16-alpine` without pgvector. Changing the
  image of a running container is out of scope, so vectors are stored as
  `double precision[]` and scored in the worker (documented limitation).

## Hardware and installed tools (2026-12-02)

- Apple M3 Pro, 18 GiB RAM shared with other projects (Chrome, a 3 GB VM),
  95 GiB free disk. Ollama 0.40.18.
- Vision: `qwen2.5vl:3b` (3.8B, Q4_K_M, 3.2 GB on disk, 2.8 GB loaded,
  Ollama capabilities `completion, vision`, no tools). First probe: correct
  JSON extraction from a synthetic screenshot in 9.7 s (4.6 s model load).
- Speech: whisper.cpp 1.9.5 (`whisper-cli`, Homebrew, already present) with
  `var/models/whisper/ggml-base.bin` (148 MB, sha256 60ed5bc3…2efe),
  downloaded into Stagehand's own folder. Reads wav, mp3, flac, ogg.
- OCR: Tesseract (Homebrew, installed for this work), `eng` data.
- PDF: pypdfium2 5.15.2 (BSD/Apache) for text, metadata and page rendering;
  Pillow 13 for image validation. python-multipart for uploads (API).
- Embeddings: `nomic-embed-text` (137M, F16, 768 dimensions, 2,048 context).
- Synthetic audio now comes from Piper with a voice trained on public-domain
  recordings ([speech-fixtures.md](../release/speech-fixtures.md)); it first
  came from macOS `say`, whose output was never published. Synthetic images
  and PDFs are drawn with Pillow. No third-party media is used.

## Design

- **Artifacts.** Table `artifacts` (owner, kind, media type, size, sha256,
  status, metadata, storage key, expiry). Bytes live in a content-addressed
  local store `ARTIFACT_STORE_DIR` (default `var/artifacts`), per owner:
  `<owner>/<sha[:2]>/<sha>`. Uploads stream to `.incoming/<uuid>.part` and
  are renamed when validated; stale parts are cleaned. Only ids and small
  metadata ever reach Redis, traces, checkpoints or workflow JSON.
- **Derived cache.** `artifact_derived` keyed by (owner, sha256, processor,
  version, params hash) holds OCR text, transcripts and extracted pages, so a
  retry, a recovered worker or a replay does not redo the work.
- **Chunks.** `artifact_chunks` (owner, artifact, embedding model, page,
  text, `double precision[]` vector). Cosine scoring in the worker.
- **Content parts.** `worker/ai/content.py`: text, image, document, audio,
  structured parts referencing artifact ids. The Ollama provider loads image
  bytes at call time. A provider that cannot take an image raises a
  capability error; nothing is dropped silently.
- **Capability registry.** `worker/ai/capabilities.py`: declared (Ollama
  `/api/show`, processor binaries present) and verified (probe results in
  `worker/ai/data/capability_probes.json`, written by
  `scripts/probe_capabilities.py` from real calls). Each worker publishes its
  registry to Redis (`stagehand:capabilities:<worker>`); the API aggregates
  live workers in `GET /models/capabilities`.
- **Capability router.** Filter eligible models first (modality, tools,
  structured output, context, availability, verified), then the existing
  policy chooses among them. Trace event `capability_filtered`. No eligible
  model: `CapabilityError`, the step fails with the reason.
- **New node types.** `vision`, `document`, `transcribe`, `retrieve`.
  New tool: `locate_evidence` (page-level evidence for extracted fields).
- **Concurrency.** `provider_slot` kinds `ollama-vision` (1), `whisper` (1),
  `ocr` (2); vision calls set a short Ollama `keep_alive`.

## Added scope (second request, same session): free tier, BYOK, self-hosting

Keep the Vercel project and URL (https://stagehand-omega.vercel.app/); budget
$0/month, at most $10; no Stripe or subscriptions added; do not deploy.

- Resource ownership modes: **Stagehand Free** (shared hosted workers and real
  local models within quotas), **BYOK** (the user's own OpenAI, Anthropic,
  Gemini or OpenAI-compatible key; charges go to their account), and
  **Self-hosted** (Docker Compose and docs; no per-user database switching
  in the hosted runtime).
- Tenant-scoped provider credentials, encrypted at rest with an
  application secret; never returned, never in workflows, Redis messages,
  traces, logs or browser storage; resolved by the worker at execution time;
  revocation applies to replays and recovery; user endpoints go through the
  existing outbound network policy (SSRF checks).
- Quotas: per user and global, atomic reservation before execution,
  reconciled after; daily reset defined; retries, recovery and multiple
  workers cannot bypass them; meaningful 429s with retry information.
- Resource-aware routing: modes free-only, BYOK-only, automatic among
  authorized providers; never a paid provider without authorization; never
  fall back to the platform's credentials when the user's fail.
- Usage dashboard: quota consumed and remaining; local versus simulated
  versus estimated versus provider-reported cost; user spending limits
  (stated as Stagehand-side limits, not provider billing limits).
- UX: Models and Providers settings, connection cards, connection test,
  capability indicators, quota meters, ownership indicators, quota-exhausted
  options (wait, connect a provider, self-host).
- Deployment preparation only: conservative limits, cost analysis.

## Merged order

| Phase | Scope | Status | Commit |
|---|---|---|---|
| 39 | Capability registry, content parts, artifact store | done | 8bb3ed8 |
| 40 | Secure ingestion API, retention | done (API 360, worker 471+1 skip) | b3f029c |
| 41 | Vision (qwen2.5vl:3b) | done (API 370, worker 480+2 skip; live test passed) | see git log |
| 42 | Documents (pdfium, Tesseract, vision) | done (API 378, worker 487+3 skip; live test passed) | see git log |
| 43 | Audio (whisper.cpp) | done (API 379, worker 491+3 skip; real whisper in tests) | see git log |
| 44 | Embeddings and retrieval (nomic-embed-text) | done (API 380, worker 496+4 skip; live test passed) | see git log |
| 45a | Provider credentials (BYOK), encryption, connectivity tests | done (API 399, worker 504+5 skip; live BYOK via Ollama /v1) | see git log |
| 45b | Quotas: per-user and global reservations | done (API 408, worker 512+5 skip) | see git log |
| 45c | Capability- and resource-aware routing | done (API 409, worker 520+5 skip) | see git log |
| 46 | Cross-modal DAG execution | done (API 410, worker 523+5 skip) | see git log |
| 47 | Multimodal evaluation | done (worker 527+5 skip; results in evals/multimodal/README.md) | see git log |
| 48 | Reference workflows A–D (+E BYOK switch) | done (API 411; 8 real runs, results in docs/workflows/multimodal.md) | see git log |
| 49 | API and frontend (artifacts, nodes, providers, quotas, usage) | done (API 413; web 84 unit, e2e multimodal 4/4, smoke 14/14) | see git log |
| 50 | Security and reliability validation | done (API 415, worker 532+5 skip; docs/multimodal/security.md) | see git log |
| 51 | Final verification | done (API 415, worker 532+5, web 84, e2e smoke 14 + multimodal 4 + real-model multimodal 1; prod build) | see git log |
| 52 | Deployment preparation and cost analysis (no deploy) | done (images built; OCR and whisper verified in the container; $0 plan = Vercel Hobby + Oracle Always Free VM) | see git log |

## Phase 41 notes

- `vision` node (`engine/nodes/vision_node.py`), shared plumbing in
  `engine/nodes/media_common.py`, capability-first selection in
  `ai/capability_router.py` (filter by verified capability, then policy; a
  `CapabilityError` lists every model considered and why it was excluded).
- Model: qwen2.5vl:3b, Q4_K_M, 3.8B parameters, about 2.6 GiB resident in
  Ollama, `keep_alive` 2m (`VISION_KEEP_ALIVE`), one call at a time
  (`ollama-vision` slot). Images are downscaled to 1280 px on the long side.
- Live evidence (2026-12-03, M3 Pro): synthetic incident screenshot ->
  `{"error_code": "4417", "region": "us-east-2"}`, 1,087 input tokens,
  512 ms warm (`STAGEHAND_LIVE_VISION=1 pytest tests/test_vision_node.py -k qwen25vl`).
- PDF pages render in a child process (`worker.media.pdf` `render`), slot `pdf`.
- Budgets reserve image patches (28 px) as input tokens; metering scrubs only
  text and structured parts of typed content.
- Trace keys added to `infra/trace_fields.json` and the API copy. Keys with
  a singular "token" are redacted, so the key is named `image_tokens_estimate`.
- Pre-existing ruff F401 in `apps/worker/benchmarks/routing_benchmark.py`
  is not from this work.

## Phase 42 notes

- `document` node (`engine/nodes/document_node.py`): modes auto, native, ocr,
  vision and combined. PDF text and page renders run in child processes. OCR
  and text are cached in `artifact_derived` (content-addressed per owner).
- Fields: each one is nullable and required in the JSON Schema, so "absent"
  is an explicit answer. `locate_evidence` (new tool, also used internally)
  gives the page and a snippet for each value; a value absent from the page
  text is flagged `not_found`. Combined mode reconciles the text and vision
  answers, prefers the grounded value and records the conflict.
- `needs_review` and `review_reasons` cover: pages without text, low OCR
  confidence, truncation, missing fields, values not found, conflicts.
- Capability router: with no configured role model, it picks the eligible
  model with the fewest input modalities (no vision model for text steps).
- Live evidence (2026-12-03): scanned invoice, combined mode,
  qwen2.5:3b plus qwen2.5vl:3b plus Tesseract gave invoice INV-7731 and total
  2480.0 with page-1 evidence; po_number null (absent, not invented); about 10 s
  end to end, cold.

## Phase 43 notes

- `transcribe` node (`engine/nodes/transcribe_node.py`). Needs a registry
  entry for whisper.cpp that is available and verified; otherwise it raises a
  `CapabilityError`. The transcript is cached per (owner, sha, model, language).
- The output carries `scope`: transcription only. No claims about tone,
  emotion, speakers or non-speech sound.
- `apps/worker/tests/data/support_call.wav` is committed (now a Piper clip,
  12.4 s), so the audio tests need no speech synthesiser.
- Live evidence (2026-12-03, on the earlier 10.9 s macOS clip): whisper.cpp
  base (148 MB ggml): WER 0.0, language en, 3 segments, 580 ms. The new clip
  passes the same test (WER at most 0.25); see
  [speech-fixtures.md](../release/speech-fixtures.md).

## Phase 44 notes

- Migration `0021_chunk_locators` (additive; applied locally) adds
  `artifact_chunks.source` and `locator` (a transcript time range).
- `worker/media/retrieval.py`: index (skipped when the artifact already has
  chunks for that model) and search (owner filter on every query; cosine in
  Python, capped at `RETRIEVAL_MAX_CHUNKS_SCANNED`).
- `retrieve` node: scope `run` (the run's artifacts) or `library` (the
  owner's indexed artifacts). Results carry a citation: file, page or time
  range. Text embeddings only; the output says so.
- Live evidence (2026-12-03): a 2-page policy PDF; query "How often do I have
  to change my password?" -> page 2 (0.714) over page 1 (0.531).

## Phase 45a notes

- Sealed boxes (`app/core/sealedbox.py`, identical worker copy): X25519 plus
  HKDF plus AES-256-GCM, with AAD = owner|credential|provider. The API holds only
  `CREDENTIAL_PUBLIC_KEY` and cannot decrypt; workers hold
  `CREDENTIAL_PRIVATE_KEY` (and `_PREVIOUS` for rotation). Local dev keys are
  in `apps/api/.env` (public) and `apps/worker/.env` (private), both
  gitignored. Generator: `scripts/credential_keys.py`.
- Migration `0022_provider_credentials` (applied locally). Revoking wipes
  the ciphertext; rotating re-activates.
- API `/providers/*`: catalog, CRUD, rotate, revoke, delete, test, and discover
  (probes need `confirm_provider_charges`). Tasks go on the Redis list
  `stagehand:provider_tasks` and carry ids only. Save-time check: steps may
  name only the owner's credentials.
- Worker: `ai/providers/byok.py` (OpenAI, Anthropic, Gemini, compatible) through
  the pinned connector HttpClient with an empty private-CIDR policy;
  `provider_tasks.py` (a thread started in `worker.main`). The agent node
  takes `credentialId`; fallback stays on the same credential; slots and 429
  back-off are keyed per credential (`byok:<id>`).
- Redaction masks trace keys that contain "credential"; the trace key is
  `provider_connection_id`.
- Prices: OpenAI from the table; others use `BYOK_DEFAULT_PRICE_PER_1K`
  (conservative estimate, `byok_default_estimate`); loopback endpoints cost
  $0 (`local_compute`).
- Verified live: the BYOK path to Ollama's OpenAI-compatible API (qwen2.5:0.5b).
  OpenAI, Anthropic and Gemini adapters are tested against a local emulator
  only (no paid keys): implemented, not live-verified.
- Flaky: one full worker run had 7 transient Postgres OperationalErrors in
  `test_router.py`; the rerun was clean.

## Phase 45b notes

- Migration `0023_quotas` (applied locally). The ledger `quota_ledger.py` has
  identical API and worker copies (a test pins them); see `docs/multimodal/quotas.md`.
- API: runs (create, replay, webhook), uploads and global storage. A 429
  handler returns Retry-After, a quota object and options; `GET /usage/quotas`.
- Worker: `worker/quotas.py` RunQuota, attached to `context.quota` and to
  `ledger.quota` by the orchestrator; `metered_generate` reserves and
  settles. OCR'd and rendered pages and whisper seconds are charged only on a
  cache miss. Open reservations are settled in the terminal transaction
  (`_usage_writer`) and by the consumer sweep. The termination reason is
  `quota_exceeded`.
- Worker tests turn quotas off by default (conftest autouse); the quota tests
  turn them on and use the test transaction.
- `docs/deployment/self-hosting.md` is referenced by the 429 options; write
  it in Phase 52.

## Phase 45c notes

- `worker/ai/resource_router.py`: candidates are hosted models (registry,
  verified) plus BYOK credentials. A credential is authorised when the step
  names it, or when the mode is `byok_only`/`auto` and the credential has
  `auto_route`. Beyond plain text, a BYOK capability counts only if that model
  passed the user's own probe (`models_json.probes`). Embeddings are hosted only.
- `media_common.model_call` walks the plan: it moves on only on
  ModelNotAvailableError or, in `auto`, on a hosted QuotaExceededError (traced
  as `resource_switched`). Ordering guarantees that no platform model is tried
  after a BYOK one. A fallback model must meet the same requirements on the
  same resource.
- Agent: `resourceMode` (step, or run_config `resource_mode`); `auto` re-runs
  the step on an authorised credential when hosted models cannot serve it.
  The default is `free_only`, so existing workflows are unchanged.
- Trace dict keys must not contain "credential" (redaction); `byok:<label>`
  is used instead.

## Phase 46 notes

- The API checks at run creation, replay and webhook that each multimodal
  step can read the artifacts it will get (`check_artifact_modalities`,
  `STEP_ACCEPTS`), with a pointer to the right step type.
- `artifacts.cached` holds a per-key lock: parallel branches over one
  artifact compute OCR or a transcript once (tested: one Tesseract call for
  two branches).
- E2E through `execute_run`: document and transcribe run concurrently, then
  an agent joins them with `{{doc.text}}` / `{{hear.text}}`.
- Fixed a pre-existing orchestrator bug: the DB-error path used `exc.orig`,
  which not every SQLAlchemyError has.
- Test helper `use_session(..., share_with_run_store=True)` for parallel
  runs over the single test session.

## Exact next task

None. Phases 39–52 are complete, and the final report is
`docs/multimodal/README.md`. Public deployment is waiting on separate
authorization; see `docs/deployment/free-tier.md`. Nothing has been pushed.

Phase 52 notes:
- Worker image: Tesseract and whisper.cpp v1.9.5.
- compose: shared `artifacts` volume; the API has the private key blanked;
  internal-only `ollama` service (profile `ollama`).
- `docker-compose.freetier.yml` (no ClickHouse; traces in Postgres) and
  `.env.freetier.example` (49 keys, all checked against the settings).
- `scripts/fetch_whisper_model.sh` (checksum-verified).
- Docs: `docs/deployment/self-hosting.md` and `docs/deployment/free-tier.md`.
- The test images `stagehand-{api,worker}:mm-check` were removed after
  verification.

Phase 51 notes:
- `apps/web/e2e/real-multimodal.spec.ts` (E2E_REAL_MULTIMODAL=1) ran
  templates B, A and C through the browser on real local models in 1.7 min.
- Screenshots: `docs/release/screenshots/real-*.jpg`.

Phase 50 notes:
- Fixed the document prompt fence escape (`document_node.fenced`).
- New worker tests in `tests/test_multimodal_security.py`:
  - injection cannot reach tools;
  - fence;
  - no content or paths in traces;
  - OCR crash fault injection;
  - vision cancel.
- New API tests: storage cap across tenants; replay keeps artifact references.
- Text-only reference workflow C was re-run (mock): completed on attempt 2.
  The results file was not updated.

Phase 49 notes:
- Web pages: /files (upload, previews), /settings/providers (Models nav item)
  and the Usage quota panel.
- Builder: media nodes, the "Files n/m" run dialog and resource-mode fields.
- Run page: media event summaries and media output views.
- Usage events carry `charge_class` in metadata_json; `/usage/summary` returns
  `by_charge_class`.
- e2e: `apps/web/e2e/multimodal.spec.ts` (SCREENSHOTS=1 writes
  docs/release/screenshots/multimodal-*.jpg). The e2e artifact store is now
  e2e/.stack/artifacts.
- The dev stack was restarted on the current code (`scripts/dev_stack.sh`).

Phase 47 results (2026-12-03, M3 Pro 18 GB, synthetic data):

| Task | Result |
|---|---|
| OCR | CER 0.0028 |
| ASR | WER 0.02 |
| Retrieval | hit@1, recall@3 and MRR all 1.0 |
| Vision QA | 5/6 (the miss: "Rectangle" for a square) |
| Invoices, modes auto/vision/combined | 24/24 fields, 0 fabricated, 20/20 evidence; 8.0 / 12.2 / 27.2 s |
