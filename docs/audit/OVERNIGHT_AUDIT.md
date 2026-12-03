# Overnight audit, Phases 53–59 (2026-12-03)

This audit was independent of the earlier phase reports. Three read-only
auditors, with no access to the earlier conclusions, reviewed:

- the worker's multimodal runtime;
- artifacts and quotas;
- BYOK credentials and providers.

Every finding below was checked against the code before it was fixed. The
B-5 and media-fallback findings were reported by two auditors independently. Paths
are relative to `apps/api/app` (API) or `apps/worker/worker` (W).

Severity scale: **High** means data or money exposure under realistic use.
**Medium** means a guarantee that is claimed but broken, or a quota or billing
bypass. **Low** means defense in depth or narrow conditions. **Info** means no
change is needed.

## Evidence re-check (Phase 53)

The raw results in `apps/worker/evals/multimodal/results/` reproduce every
reported figure:

- OCR CER 0.0028 over 6 items.
- WER 0.02 over 5 items, with real-time factor 0.12 (about 8× faster than
  real time).
- Retrieval hit@1, recall@3 and MRR all 1.0 over 9 queries.
- Vision QA 5/6. The miss is `vq_shape2`: expected "square", got "Rectangle".
- Invoices: field accuracy 1.0 in auto, vision and combined modes, with 0
  fabricated values, 4 absent fields and 20/20 evidence.

The run metadata records the hardware (arm64, 18 GB), Ollama 0.40.18, the
model digests (qwen2.5:3b 357c53fb659c, qwen2.5vl:3b fb90415cde1e,
nomic-embed-text 0a109f422b47) and the whisper model (ggml-base). The data is
synthetic and the hardware is an M3 Pro with Metal GPU acceleration.

## Findings

| ID | Sev | Area | Finding | Status |
|---|---|---|---|---|
| T-1 | Medium | Traces | A ClickHouse insert failure dropped the batch, so outages (16 OOM restarts, see Phase 59) lost history. A worker started during an outage disabled ClickHouse for its lifetime and wrote to `trace_events_pg`, which the API does not read in ClickHouse mode. | **Fixed** 5ac754a |
| T-2 | Low | Traces | The diff, eval and usage readers did not de-duplicate ClickHouse rows by `event_id`; only the trace timeline did. | **Fixed** 5ac754a |
| B-1 | Medium | BYOK | The AAD binds owner, credential id and provider but not `base_url`. An attacker with database write access (the threat model's "compromised API") could repoint an openai_compatible row and have the worker send the key to their host. | **Fixed** Phase 56 |
| B-2 | Medium | BYOK | BYOK HTTP calls do not register with the cancellation scope. Timeout or cancel abandons the thread and the retry sends a second, billed request. The socket timeout is per operation, not an overall deadline. | **Fixed** Phase 56 |
| B-3 | Medium | BYOK | The per-credential daily spend limit is skipped when `QUOTA_ENABLED=false`, yet the UI says it is enforced. Gemini `thoughtsTokenCount` is not billed as output. | **Fixed** Phase 56 |
| B-4 | Low | BYOK | Revocation is checked once per node, not per call. Retries, fallback and tool loops reuse the opened provider. | **Fixed** Phase 56 |
| B-5 | Low | BYOK | Media nodes: after a BYOK candidate fails, the fallback is built from `candidates[0]` (the free model). No charge to the user, but it crosses the resource boundary. | **Fixed** Phase 56 |
| B-6 | Low | BYOK | `localhost.` and `ip6-localhost` pass the "loopback endpoints disabled" gate. Limited by https and certificate verification. | **Fixed** Phase 56 |
| B-7 | Medium | BYOK | OpenAI request shape: `max_tokens` and `temperature` are rejected by reasoning models (o-series, GPT-5 family); `json_object` needs "json" in the prompt. The emulator shares these assumptions. | **Fixed** Phase 56 |
| B-8 | Low | BYOK | Gemini 2.5 thinking can consume `maxOutputTokens=8` in probes. Anthropic rejects empty text blocks. | **Fixed** Phase 56 |
| B-9 | Low | BYOK | Error text is truncated to 300 characters before the key is scrubbed, so a key split by the cut survives in part. Redaction has no pattern for Google `AIza…` keys. | **Fixed** Phase 56 |
| B-10 | Info | BYOK | `insufficient_quota` 429 is retried as transient. An HTTP-date `Retry-After` is ignored. | **Fixed** Phase 56 |
| B-11 | Info | BYOK | Rotation supports one previous key; there is no re-seal tooling. | Documented (security.md) |
| B-12 | Info | BYOK | NAT64 `64:ff9b::/96` is not unmapped. | documented |
| Q-1 | Medium | Usage | The worker writes usage rows with empty `metadata_json`, so `charge_class` exists only for API backfill. The Phase 49 "who pays" split shows all real calls as unclassified. | **Fixed** Phase 57 |
| Q-2 | Medium | Quotas | MP3, OGG and some FLAC files have no measured duration: no audio cap, billed by `size/32000`. A failed or timed-out transcription or OCR is charged 0, so it is a free CPU burn. | **Fixed** Phase 57 |
| Q-3 | Medium | Quotas | LLM-as-judge (when `JUDGE_MODEL` is set) calls hosted Ollama without a quota reservation. | **Fixed** Phase 57 |
| Q-4 | Medium | Artifacts | Retention runs only at API start-up (500 rows per pass). The worker's `load` ignores `expires_at`, so expired artifacts remain readable and count toward storage. | **Fixed** Phase 55 |
| Q-5 | Low | Artifacts | The "in use" protection omits `needs_reconciliation` runs and ids referenced in node config. Validate and delete race. | **Fixed** Phase 55 |
| Q-6 | Low | Artifacts | Storage and count caps are read-then-write; concurrent uploads can overshoot. Bounded by the atomic daily `upload_bytes` and a 30/min rate limit. | **Fixed** Phase 57 |
| Q-7 | Low | Artifacts | MP3 and OGG signature checks are shallow. Mitigated by nosniff and a CSP sandbox on content. | **Fixed** Phase 57 |
| Q-8 | Low | Artifacts | A preview cache write is not atomic, so a truncated PNG can be served afterwards. | **Fixed** Phase 55 |
| Q-9 | Low | Artifacts | PDF and preview child processes have no memory limit. Image decode runs in the API thread pool. | **Fixed** Phase 55 |
| Q-10 | Low | Quotas | A refused call still settles one `inference_requests` reservation. | **Fixed** Phase 56 |
| Q-11 | Low | Quotas | Embedding calls are not metered. | **Fixed** Phase 57 |
| Q-12 | Info | Config | `MODEL_PROVIDER=auto` with `OPENAI_API_KEY` set sends free calls to a paid platform key. `BYOK_ALLOW_LOOPBACK_ENDPOINTS=true` lets BYOK reach the platform's Ollama. | **Fixed** Phase 57 |
| M-1 | **High** | Media | The OCR page render has no pixel cap (`document_node` calls `render_page_isolated` without `max_side`), and child processes have no memory limit. A one-page PDF about 14,400 pt wide renders at 200 dpi to about 40k×40k px, several GB, which can OOM the worker host. Retrieval indexing uses the same path. | **Fixed** Phase 55 |
| M-2 | Medium | Media | Only the document node fences extracted text. Transcripts, vision output and retrieved chunks reach agent prompts (including tool loops) unfenced. If an agent allowlists a side-effect tool, injected text can steer its arguments. | **Fixed** Phase 54 (fence plus side-effect gate) |
| M-3 | Low | Quotas | A process death mid-OCR or mid-whisper charges the stale reservation in full, then the recovered run charges again. | Accepted, documented in quotas.md |
| M-4 | Low | Quotas | A vision retry after a timeout re-renders PDF pages and charges `document_pages` twice. | Open (low): a retry after a timed-out render charges pages twice |
| M-5 | Low | Caching | Capability probes are keyed by model name, not digest. OCR, whisper and retrieval index keys omit tool or binary versions and processing config, so a re-pull or upgrade is not re-validated or re-indexed. | **Fixed** Phase 54: probes bound to model digests; OCR and whisper keys versioned. Open (low): the retrieval index key omits processor versions |
| M-6 | Low | Media | Unparseable model JSON in the document node makes every field null, reported as "not in the document"; a model failure looks like absence. | **Fixed** Phase 54 |
| M-7 | Low | Media | The worker trusts API-only limits: `maxPages`, `timeoutMs`, and in-process image decode. | **Fixed** Phase 55 |
| M-8 | Low | Artifacts | Retrieval `search` does not check `artifacts.status`, so chunks inserted while a delete races can stay searchable (same tenant). | **Fixed** Phase 55 |
| Q-13 | Info | Quotas | The global row is a hot lock. Settle can overshoot after the fact. `usage_by_day` uses the database session's date. | documented |

## Verified OK (with evidence, condensed)

- **Sealed box.** Each seal uses a fresh ephemeral X25519 key, HKDF-SHA256
  and AES-256-GCM with a random nonce. The API holds only the public key, and
  compose blanks the private key for the api service. No API response, Redis
  task, trace or `repr` carries the key.
- **Tenancy.**
  - The worker re-checks owner and status on every credential and artifact
    load.
  - The owner is taken from the Workflow row, not from the job.
  - Replay and recovery re-load credentials and artifacts.
- **Paid authorization.**
  - Auto mode uses only credentials with `auto_route` set.
  - A step that names a credential uses only that credential.
  - Agent fallback stays on the same credential.
  - Probes require `confirm_provider_charges`.
- **SSRF.**
  - The host is resolved once, every address is checked, and the connection
    is pinned to the checked address.
  - Redirects are not followed.
  - Metadata, link-local, private and reserved addresses are refused, and
    IPv4-mapped and 6to4 addresses are unmapped first.
- **Provider wire formats.**
  - Anthropic: `x-api-key`, version header, top-level `system`, base64 images.
  - Gemini: key sent in the `x-goog-api-key` header, never in the URL.
  - OpenAI: data-URI images.
- **Quota ledger.** Reservations use a conditional upsert in a savepoint (all
  scopes or none). Settle happens exactly once. The API and worker copies are
  identical. Concurrency tests exist.
- **Metering.**
  - Every engine model call is metered, including each retry and fallback.
  - Reservations are settled on cancel, timeout, provider error and crash
    (terminal transaction plus a 60-minute sweep).
  - Quota days are UTC.
- **Uploads.**
  - The size cap is enforced while streaming, and part files are cleaned up.
  - The type is detected from content.
  - Pixel caps are checked before decoding.
  - PDFs are parsed in a time-limited child process.
  - There is no path traversal: storage keys are generated by the server.
- **Ownership and replay.** Ownership is checked on every route (404 for a
  foreign id). Replay of a deleted artifact returns 409.
- **Usage totals.** Retries are not double counted: only `model_completed`
  becomes a usage row, and recovered runs replace their rows.
- **Claims.** No claim of live connectivity to OpenAI, Anthropic or Gemini was
  found. The docs say these were tested against an emulator only.

## Multimodal reliability matrix (Phase 54)

Each scenario was checked against an existing or new deterministic test.
No large inference experiment was run.

| Scenario | Behaviour | Evidence |
|---|---|---|
| Worker crash during OCR | The derived result is not cached. The retry recomputes and charges once in-process. A dead process is charged at settle (M-3, accepted). | `test_multimodal_security::test_a_crash_during_ocr_charges_nothing_and_the_retry_charges_once` |
| Transcription timeout or crash | whisper is killed as a process group. The run is charged for the work (Q-2). | `test_worker_quotas::test_refused_calls_and_processing_failures_are_charged_fairly` |
| Interrupted vision call | Cancellation stops the step; nothing stays reserved. | `test_multimodal_security::test_cancelling_a_vision_call_stops_the_step_and_leaves_nothing_reserved` |
| Interrupted BYOK or connector HTTP call | The socket is closed on cancellation and at the deadline (B-2). | `test_http_abort.py` |
| Model unavailable | The step moves only to a model with the same verified capability, never to a text-only model. | `test_resource_routing::test_unavailable_model_moves_only_to_a_compatible_one` |
| Artifact deleted or expired before replay | Replay returns 409 with the reason. The worker refuses expired artifacts by name. | `test_artifacts::test_delete_and_retention`, `test_retrieve_node::test_deleted_or_expired_artifacts_drop_out_of_library_search` |
| Artifact deleted while a run needs it | Deletion is refused (409) for queued, running and needs_reconciliation runs (Q-5). | `test_artifacts::test_runs_awaiting_reconciliation_keep_their_artifacts` |
| Duplicate delivery and recovery | Checkpoint writes are fenced. Derived-cache rows are content-addressed and idempotent. Usage rows are replaced, not appended. | existing durable-execution suite; audit "Verified OK" |
| Cross-tenant cache | Derived results are keyed by owner, sha256, processor, version and params. Chunks are owner-filtered. | `test_multimodal_core::test_preprocessing_cache_is_content_addressed`, `test_retrieve_node::test_tenants_never_see_each_others_chunks` |
| Stale cache after an upgrade | OCR keys include the engine version and render cap. Transcript keys include the model size. Probes are bound to digests (M-5). | `test_media_limits::test_probe_results_do_not_carry_over_to_a_different_build` |
| Failed preprocessing before a side effect | Media errors are permanent and fail the step, so downstream tool nodes do not run. Agents reading uploads cannot call side-effect tools unless the workflow opts in (M-2). | `test_multimodal_security::test_agents_reading_uploads_cannot_use_side_effect_tools_unless_opted_in` |
| Unparseable model output | Reported as a model failure, not as absent fields (M-6). | `test_document_node::test_an_unreadable_model_answer_is_not_reported_as_absent_fields` |

