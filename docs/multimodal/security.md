# Multimodal and provider security: validation (Phase 50)

This page maps every audit item from the two specs to the code that enforces
it and the test that proves it:

- the multimodal extension's Phase 50 list (14 items);
- the free-tier/BYOK test list (17 items).

Paths are relative to `apps/`. "API" tests run with
`cd apps/api && .venv/bin/python -m pytest`, and "worker" tests with
`cd apps/worker && .venv/bin/python -m pytest`. The e2e tests are in
`apps/web/e2e/`.

Routine regression tests use deterministic providers:

- the mock provider;
- scripted fakes;
- an in-process HTTP emulator of OpenAI, Anthropic and Gemini
  (`FakeProviders` in `worker/tests/test_byok.py`).

Integration checks use real free local models (Ollama, whisper.cpp,
Tesseract). **No paid API key was used anywhere.** For hosted providers,
the code paths (wire format, auth headers, errors, rate limits) are tested
against the emulator. Live connectivity was verified only against an
OpenAI-compatible endpoint (local Ollama `/v1`). See
[Implemented vs. verified](#implemented-vs-verified).

## Findings fixed in this phase

| Finding | Severity | Fix |
|---|---|---|
| A document could close the extraction prompt's fence: text containing `DOCUMENT>>>` ended the `<<<DOCUMENT … DOCUMENT>>>` block early, so the text after it appeared outside the fence. | Low: the step has no tools, its output is schema-checked JSON, and downstream agents keep their allowlists. Still a prompt-hygiene gap. | `document_node.fenced()` neutralises both markers in document text. Test: `test_document_text_cannot_close_the_prompt_fence`. |
| The usage page could not tell free local inference from estimated provider charges, or simulated costs. | Product correctness | Usage events record `charge_class` and `usage_source`; `/usage/summary` returns `by_charge_class` (Phase 49). |

No other new vulnerabilities were found. The items below were already
enforced by Phases 39–49; this phase added tests where a direct one was
missing.

## Multimodal extension (Phase 50 list)

| Item | Enforced by | Test(s) |
|---|---|---|
| Cross-tenant artifact access | Every artifact query filters by owner. Another tenant's id returns 404, like a missing one. Run inputs, retrieval chunks and the worker loader all check the owner. | API `test_artifacts.py::test_tenant_isolation`, `::test_run_input_artifacts_are_checked`; worker `test_vision_node.py::test_other_tenants_artifacts_are_unreadable`, `test_retrieve_node.py::test_tenants_never_see_each_others_chunks`, `test_multimodal_core.py::test_artifact_load_checks_owner_and_storage` |
| Malicious file uploads | Type is sniffed from bytes, not the name. Rejected: scripts, empty files, truncated images, malformed PDFs, non-UTF-8 text. Filenames are sanitised. Bytes are stored by checksum, never at a user-chosen path. | API `test_artifacts.py::test_rejections`, `::test_safe_filename` |
| Resource exhaustion | Limits on size (413), pixels (decompression bombs refused), PDF pages, audio seconds and the upload rate. PDF rendering and text extraction run in child processes with timeouts. Concurrency slots cover vision, OCR and pdf. Per-user and global daily quotas apply. | API `test_rejections`, `test_quotas.py::*`; worker `test_vision_node.py::test_pdf_pages_render_in_a_child_process`, `test_worker_quotas.py::*` |
| Embedded prompt injection | Uploaded content is data: the document text is fenced, and extraction is never offered tools. An agent that reads document text can only call its allowlisted tools, whatever the model says. | worker `test_multimodal_security.py::test_instructions_inside_a_document_cannot_reach_tools` (the scripted model *obeys* the injection; the allowlist refuses; no notification is sent), `::test_document_text_cannot_close_the_prompt_fence` |
| Untrusted document content | Extracted values are checked against the page text (`locate_evidence`). Absent fields stay null, and unverified values or conflicts go to review. | worker `test_document_node.py::test_fields_carry_page_evidence_and_missing_values_stay_null`, `::test_combined_mode_reconciles_and_records_conflicts` |
| Unauthorized tool invocation | Explicit per-agent allowlists. Repeated violations fail the run (`agent_policy_violation`). Model output cannot change permissions. | worker `test_dynamic_agent.py::test_unauthorized_tool_is_never_executed_and_repeated_requests_fail`, `test_multimodal_security.py::test_instructions_inside_a_document_cannot_reach_tools` |
| Artifact retention | Expiry purge (it skips artifacts an active run needs). Delete is refused while a queued or running run uses the artifact. Abandoned partial uploads are cleaned. | API `test_artifacts.py::test_delete_and_retention`, `::test_abandoned_parts_are_cleaned` |
| Sensitive data leakage | Traces, queue messages and checkpoints carry artifact ids, 12-character checksums and metadata only: never bytes, paths or full text. Secret-shaped strings are scrubbed from prompts. | worker `test_multimodal_security.py::test_traces_carry_references_not_file_content_or_paths`, `test_vision_node.py::test_secret_scrubbing_keeps_typed_parts`, `test_multimodal_core.py::test_parts_become_ollama_images_without_bytes_in_the_message`; API `test_run_input_artifacts_are_checked` (the job holds the id, not the checksum) |
| Invalid model capability declarations | Only a recorded probe of a real call makes a capability "verified". A "declared" capability is eligible for plain text only. Model names never imply capabilities. | worker `test_multimodal_core.py::test_capability_states`, `::test_registry_never_claims_untested_capabilities`, `::test_recorded_probes_exist_for_the_shipped_models` |
| Incompatible model selection | The capability router filters before policy. If an image is required, there is no silent text fallback, and inputs are never dropped. Pinned and fallback models must have the capability. | worker `test_vision_node.py::test_no_vision_model_is_an_explicit_error_not_a_text_fallback`, `::test_pinned_and_fallback_models_must_see_images`, `::test_fallback_only_to_another_vision_model`, `test_multimodal_core.py::test_document_and_audio_parts_are_refused_not_dropped`; API `test_artifacts.py::test_runs_refuse_artifacts_a_step_cannot_read` |
| Worker crashes during preprocessing | Results are cached by content and processor version. A crashed step re-runs; finished pages are reused; a killed OCR caches nothing and charges nothing. Durable checkpoints mean finished steps never re-run. | worker `test_multimodal_security.py::test_a_crash_during_ocr_charges_nothing_and_the_retry_charges_once` (fault injection), `test_multimodal_core.py::test_preprocessing_cache_is_content_addressed`, durable suites (`test_durable.py`, `test_parallel_durable.py`, `test_distributed_invariants.py`) |
| Cancellation during multimodal inference | `cancel_event` aborts the in-flight attempt and schedules no retry. Reservations settle. | worker `test_multimodal_security.py::test_cancelling_a_vision_call_stops_the_step_and_leaves_nothing_reserved` (stops in under 1.5 s with a 3 s model call), `test_cancellation.py::*` |
| Duplicate side effects | Idempotent tool receipts keyed by run, node and call index. A replay or recovery reuses the receipt. | worker `test_distributed_invariants.py::test_reused_receipt_flags_changed_input`, `test_dynamic_agent.py::test_duplicate_identical_call_is_not_repeated`; the demo records one ticket per run with its `idempotency_key` (`demos/results/multimodal_runs.json`) |
| Replay correctness | A replay keeps the same artifact references, re-checks ownership and modality, and is refused with a reason if an artifact was deleted. | API `test_artifacts.py::test_replay_reuses_the_same_artifacts_and_rechecks_them`, `::test_delete_and_retention` (the replay after deletion returns 409) |

## Free tier and BYOK test list

| Item | Test(s) |
|---|---|
| Cross-tenant credential isolation | API `test_providers_api.py::test_other_tenants_get_404_everywhere`, `::test_workflows_may_only_name_their_owners_credentials`; worker `test_byok.py::test_credentials_are_bound_to_owner_status_and_key` |
| Credential encryption | API `test_providers_api.py::test_sealed_key_opens_only_with_the_private_key_and_its_own_binding` (X25519 + HKDF + AES-256-GCM; the AAD binds owner, credential and provider; the API holds only the public key), `::test_create_never_returns_the_key_and_stores_only_ciphertext`, `::test_sealedbox_copies_are_identical` |
| Credential revocation | API `::test_test_task_carries_ids_only_and_revocation_blocks_it`; worker `test_byok.py::test_revoked_credential_fails_without_substitution` (the ciphertext is wiped; there is no fallback to platform credentials) |
| Unauthorized provider access | worker `test_resource_routing.py::test_byok_only_requires_an_authorised_credential`; API `::test_workflows_may_only_name_their_owners_credentials` |
| Free quota enforcement | API `test_quotas.py::test_daily_run_quota_returns_429_with_reset_and_options`; worker `test_worker_quotas.py::test_exhausted_quota_stops_the_call_before_the_provider`, `::test_a_run_that_hits_its_quota_ends_as_quota_exceeded` |
| Concurrent quota reservations | API `test_quotas.py::test_concurrent_reservations_never_exceed_the_limit` (12 threads, 5 slots), `::test_reserve_settle_is_idempotent_and_bounded`, `::test_all_scopes_or_none` |
| Retry accounting | worker `test_worker_quotas.py::test_retries_count_each_attempt` |
| Recovery accounting | API `test_quotas.py::test_open_reservations_are_charged_in_full_when_stale`; worker `test_worker_quotas.py::test_open_reservations_are_charged_when_the_run_settles`, `test_multimodal_security.py::test_a_crash_during_ocr_charges_nothing_and_the_retry_charges_once` |
| Provider rate-limit exhaustion | worker `test_byok.py::test_rate_limits_are_isolated_per_credential`, `test_ollama_provider.py::test_overload_maps_to_rate_limit_with_retry_after`, `test_scheduler.py::test_rate_limit_retry_after_is_honored` |
| Budget enforcement | worker `test_budget.py::*` (per-run cost and token budgets, reservation before the call), `test_worker_quotas.py::test_byok_calls_use_the_credentials_spend_limit_not_platform_quota` |
| Paid-model authorization | worker `test_resource_routing.py::test_free_only_never_spends_a_users_key`, `::test_auto_without_an_authorised_key_keeps_the_quota_error`; API `test_providers_api.py::test_discover_with_probes_needs_explicit_consent` |
| Free-to-BYOK transitions | worker `test_resource_routing.py::test_auto_moves_to_an_authorised_key_when_hosted_quota_runs_out`; live in demo E (`docs/workflows/multimodal.md`) |
| Incompatible model selection | worker `test_resource_routing.py::test_byok_vision_needs_a_passed_image_probe`, `::test_embeddings_stay_on_hosted_models`, plus the multimodal rows above |
| Model availability | worker `test_resource_routing.py::test_unavailable_model_moves_only_to_a_compatible_one`, `::test_a_failing_key_is_never_replaced_by_platform_models` |
| Secure outbound provider connections | API `test_providers_api.py::test_custom_endpoints_are_checked` (https only, no link-local or metadata addresses, no credentials in URLs), `::test_official_providers_cannot_be_redirected`, `::test_loopback_endpoint_allowed_when_self_hosted`; worker `test_byok.py::test_endpoint_policy_for_custom_endpoints` (checked again at call time) |
| Secret redaction | API `test_providers_api.py::test_validation_errors_do_not_echo_the_key`; worker `test_byok.py::test_key_never_reaches_traces_errors_or_reprs`, `::test_provider_tasks_record_results_without_secrets`; e2e `multimodal.spec.ts` (the key is absent from the DOM, localStorage and sessionStorage after saving) |
| Storage quotas | API `test_quotas.py::test_upload_quota`, `::test_platform_storage_cap_applies_to_every_tenant` |

## Implemented vs. verified

| Provider | Implemented | Verified how |
|---|---|---|
| Stagehand-hosted (Ollama) | yes | live: every multimodal demo and eval run |
| OpenAI-compatible endpoint | yes | **live**, against local Ollama `/v1`: connectivity test, then real generation in demo E |
| OpenAI | yes | emulator only: wire format, `Authorization` header, errors, 429; no live call (no key used) |
| Anthropic | yes | emulator only: `x-api-key`, `anthropic-version`, errors |
| Gemini | yes | emulator only: `x-goog-api-key`, model listing with declared capabilities |

A hosted provider's capabilities count as verified only after the user runs
an opt-in probe through their own key. Until then, models listed by the
provider are "declared" and are used for plain text only.

## Text-only workflows still work

The full API and worker suites pass. So do the e2e smoke suite (14 tests:
builder, live run, CSP) and the text-only reference workflow C (mock
provider). Graphs without media steps take the same code path as before
Phase 39. The only additions on that path are the quota hooks, which are
no-ops when quotas are off, and the capability filter, which admits every
text model.

## Credential keys: rotation, backup and the overnight fixes (Phase 56)

**Sealing (v2).** A credential is sealed under
`stagehand/credential/v2|owner|credential id|provider|base URL`.

- Binding the endpoint means a database writer cannot repoint an
  OpenAI-compatible credential at their own host: the key no longer opens
  (audit B-1).
- Rows sealed before this change (v1) still open for OpenAI, Anthropic and
  Gemini, whose endpoints are fixed in code.
- **OpenAI-compatible credentials saved before this change must be saved
  again** (Models and providers → rotate the key). Until then the worker
  refuses them with "save the key again".

**Who holds which key.**

- `CREDENTIAL_PUBLIC_KEY`: the API, used to seal.
- `CREDENTIAL_PRIVATE_KEY`: workers only. Compose blanks it for the API
  container.
- Generate a pair with `scripts/credential_keys.py`.

**Backup.** Back up the private key separately from the database, for example
in a password manager or a secrets store, never in the repository or in a
database dump. If it is lost, every stored credential is unreadable: users
must enter their keys again. Nothing else is lost.

**Rotation.**

1. Generate a new pair.
2. Set the new private key as `CREDENTIAL_PRIVATE_KEY` and the old one as
   `CREDENTIAL_PRIVATE_KEY_PREVIOUS` on the workers, and the new public key on
   the API.
3. Deploy the workers before the API.
4. Ask users to re-save their keys, or wait: a re-save re-seals the key under
   the new key. The `key_id` column shows which rows still use the old key.
5. When no rows use the old key, remove `CREDENTIAL_PRIVATE_KEY_PREVIOUS`.

Only one previous key is supported. There is no bulk re-seal tool, because
the API cannot open rows by design.

**Other fixes from the overnight audit**

| ID | Fix | Test |
|---|---|---|
| B-2 | BYOK and connector HTTP calls close their socket on cancellation and at the overall deadline. Before, a slow-drip response ran past the deadline and a timed-out attempt kept its request open while the retry sent another. | `test_http_abort.py` |
| B-3 | A credential's daily spend limit is enforced even with `QUOTA_ENABLED=false`. Gemini thinking tokens are billed as output. | `test_byok.py::test_provider_specific_request_shapes`, `test_worker_quotas.py` |
| B-4 | A revoked or deleted key stops the next call of a step already running: retries, fallback and tool-loop turns. | `test_byok.py::test_revoking_a_key_stops_the_next_call_of_a_running_step` |
| B-5 | A media step's fallback is planned for the candidate that failed, so a failing personal key never falls back to a hosted model. | `test_resource_routing.py::test_a_failing_key_in_a_media_step_never_falls_back_to_a_hosted_model` (fails on the old code) |
| B-6 | `localhost.`, `ip6-localhost` and `*.localhost` count as loopback. | API and worker tests |
| B-7, B-8 | OpenAI: `max_completion_tokens`, and no temperature for o-series and GPT-5 models. JSON mode always mentions "json". Anthropic never gets an empty text block. Probes allow 256 output tokens. **Checked against the emulator only**, following each provider's public API reference. | `test_byok.py::test_provider_specific_request_shapes` |
| B-9 | Error text is scrubbed of the key before it is truncated. Google `AIza…` keys are redacted from logs. | `test_byok.py` |
| B-10 | A 429 meaning an exhausted account (`insufficient_quota`, per-day quota) is not retried. HTTP-date `Retry-After` values are honoured. | `test_byok.py::test_exhausted_account_429_is_not_retried_and_http_dates_are_honoured` |

Live connectivity is still verified only for an OpenAI-compatible endpoint
(local Ollama `/v1`). OpenAI, Anthropic and Gemini are tested against the
local emulator only, because no paid key was used.

## Uploaded content is data (Phase 54, audit M-2)

Document, vision, transcribe and retrieve steps mark their output
`content_origin: "uploaded_media"`. An agent whose input carries that mark:

- receives it inside `<<<UNTRUSTED_CONTENT … UNTRUSTED_CONTENT>>>`, with a
  system note telling the model to treat it as data. Copies of the markers
  inside the content are neutralised.
- in tool mode, cannot use side-effect tools (tickets, notifications) unless
  the step sets `allowSideEffectsOnUploadedContent: true`. The run fails with
  `agent_policy_violation` and a clear message. Read-only tools stay
  available.

The fence lowers the chance that a model follows injected text, but does not
remove it. The tool gate and the saved allowlist are the hard boundaries.

