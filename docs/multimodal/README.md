# Multimodal runtime, free tier and BYOK: final report

This covers Phases 39–52, built on branch `enhancement-iii` with local
commits only. Stagehand workflows can now read **images, documents (native
PDF and scans) and speech**, and search them. They run on free local models
by default, within daily quotas, and can use the user's own provider key when
the user authorizes it. Every claim below links to a test or a recorded run.

## 1. Modalities

| Modality | Step | Engine (local, free) | What it does, and does not |
|---|---|---|---|
| Images | `vision` | qwen2.5vl:3b via Ollama | Questions about screenshots, charts and photos, with optional JSON Schema output. PDF pages are rendered to images in a child process. If no verified vision model exists the step errors; it **never** falls back to text silently. |
| Documents | `document` | pypdfium2 (text layer), Tesseract 5 (OCR), qwen2.5vl:3b (vision mode) | Modes auto, native, ocr, vision and combined. Extracted fields carry **page evidence**. An absent field is null, never invented. Unverified values or conflicts go to review. |
| Speech | `transcribe` | whisper.cpp base (v1.9.5) | **Speech-to-text only**, with timestamps. Tone, emotion, speaker identity and non-speech audio are *not* analysed, and the output says so. |
| Search | `retrieve` | nomic-embed-text, cosine similarity in Postgres | Owner-scoped semantic search over run or library artifacts, with citations (file, page, time range). **Text embeddings only:** images and audio are searched through their extracted or transcribed text, not cross-modal embeddings. |

## 2. Capability matrix (recorded probes, not model names)

`apps/worker/worker/ai/data/capability_probes.json` was recorded on
2026-12-03 on this machine. "Verified" means a real call passed a probe.
Declared-only capabilities are eligible for plain text only.

| Model / processor | Size | text | JSON | tools | images | embed | speech | OCR | PDF text |
|---|---|---|---|---|---|---|---|---|---|
| qwen2.5:0.5b | 397 MB | ✓ | ✓ | ✓ | – | – | – | – | – |
| qwen2.5:3b | 1.9 GB | ✓ | ✓ | ✓ | – | – | – | – | – |
| llama3.2:3b (judge) | 2.0 GB | ✓ | ✓ | ✓ | – | – | – | – | – |
| qwen2.5vl:3b | 3.2 GB | ✓ | ✓ | – | ✓ | – | – | – | – |
| nomic-embed-text | 274 MB | – | – | – | – | ✓ | – | – | – |
| whisper.cpp base | 148 MB | – | – | – | – | – | ✓ | – | – |
| Tesseract 5 | (system) | – | – | – | – | – | – | ✓ | – |
| pdfium | (library) | – | – | – | – | – | – | – | ✓ |

BYOK providers (OpenAI, Anthropic, Gemini, OpenAI-compatible) start as
"declared". A capability becomes verified only after the user runs an
opt-in probe through their own key.

## 3. Architecture

```text
browser ─ upload ─▶ API: sniff type, limits, quota, store by sha256 (owner-scoped) ─▶ artifacts volume
        ─ run {input.artifacts: name→id} ─▶ API: validates ownership and that each step can read the kind
                                            ─▶ Redis job (ids only) ─▶ worker
worker: DAG scheduler ─▶ media step ─▶ load artifact (owner check) ─▶ derived cache (owner, sha, processor, version)
          │                              (OCR / pdf / whisper / embeddings; per-key lock; child processes)
          ├─ capability_router: required capabilities → eligible models (verified only), trace capability_filtered
          ├─ resource_router: free_only | byok_only | auto → candidate plan, trace resource_switched
          ├─ metering: budget reservation + daily quota reservation before every call, settled after
          └─ trace events: references and summaries only (no bytes, paths or full text)
```

Details:

- Credentials: [quotas.md](quotas.md) and [security.md](security.md).
  Keys are sealed with X25519, HKDF and AES-GCM; the API holds only the
  public key.
- Quotas: Postgres ledger with conditional reservations.

## 4. Inventory

Worker:

- **Nodes:** `worker/engine/nodes/{vision,document,transcribe,retrieve}_node.py`, `media_common.py`.
- **Media processing:** `worker/media/{pdf,ocr,audio,retrieval,samples,metrics}.py`.
- **Routing:** `worker/ai/{capabilities,capability_router,resource_router}.py`.
- **BYOK:** `worker/ai/providers/byok.py`, `worker/provider_tasks.py`.
- **Quotas:** `worker/quota_ledger.py`, `worker/quotas.py`.
- **Tools and security:** `worker/tools/evidence.py`, `worker/security/sealedbox.py`.

API:

- **Artifacts:** `app/services/artifact_service.py`, `app/api/routes/artifacts.py`.
- **Provider credentials:** `app/services/provider_credentials.py`, `app/api/routes/providers.py`.
- **Quotas and usage:** `app/services/quota_service.py`; `usage_service` charge classes.
- **Templates:** `app/services/multimodal_workflows.py` (4 templates).
- **Migrations:** 0020–0023.

Web:

- **Pages:** `features/files/*` (Files page), `features/settings/ProvidersPage.tsx` (Models and providers), `features/usage/QuotaPanel.tsx`.
- **Builder:** `features/builder/{MediaNodeFields,RunArtifacts}.tsx`.
- **Run views:** `features/runs/{MediaEventSummary,MediaOutputView}.tsx`.

Ops:

- `docker-compose.freetier.yml`, `.env.freetier.example`.
- `scripts/fetch_whisper_model.sh`, `scripts/credential_keys.py`.
- The worker image now includes Tesseract and whisper.cpp.

## 5. Hardware and resources

Development and every measurement used an Apple M3 Pro with 18 GB RAM
(Metal GPU), Ollama 0.40.18 and Docker via Colima. Running everything takes
about 6–8 GB at peak, with one model resident at a time. The largest model
is qwen2.5vl:3b at about 3.2 GB. No model larger than 3.2 GB was downloaded
for this work, and models were unloaded after each evaluation group.

## 6–7. Real inference results and metrics

These were measured on synthetic data with exact references
(`apps/worker/evals/multimodal/README.md`):

| Task | Result |
|---|---|
| OCR (Tesseract) | CER mean 0.0028, max 0.0169; about 100 ms per image |
| Speech (whisper.cpp base) | WER mean 0.02, max 0.10; 5/5 English detected; real-time factor 0.12 |
| Retrieval (nomic-embed-text) | hit@1 1.0, recall@3 1.0, MRR 1.0 (9 queries) |
| Vision QA (qwen2.5vl:3b) | 5/6 exact; the miss was "Rectangle" for a square; about 1,080 input tokens per image |
| Invoice fields (6 invoices × 3 modes) | 24/24 fields per mode, 0 fabricated, 20/20 present fields located with page evidence; mean 8.0 s (auto), 12.2 s (vision), 27.2 s (combined) |

The data is synthetic and clean. These numbers show the pipeline works; they
**do not** predict accuracy on real-world scans or recordings.

## 8. Workflow evidence

[../workflows/multimodal.md](../workflows/multimodal.md) records eight
real runs through a real API and worker:

- document review: approve, review, approve;
- visual triage;
- urgent and routine calls;
- a three-branch cross-modal briefing;
- the switch from hosted models to the user's own key.

The doc lists the weak spots, including one wrong intent label and an
over-committing reply. The same templates were driven **through the
browser** on real models in Phase 51 (`apps/web/e2e/real-multimodal.spec.ts`).

## 9. Security findings and guarantees

See [security.md](security.md): 31 audit items, each mapped to its
enforcement and tests.

Fixed during the work:

- **Prompt fence escape.** Document text could close the extraction prompt's
  fence. It is now neutralised.
- **Self-hosting containers did not share uploads.** Each container had its
  own artifact store; they now share a volume.
- **The API container received the private key** in compose. It is now
  blanked.

Guarantees, each tested:

- Keys are never returned or logged, and never appear in traces, queue
  messages or browser storage.
- Tenants are isolated for both artifacts and credentials.
- There is no free-to-paid routing without authorization.
- A failing key never falls back to platform credentials.
- Uploaded content cannot reach tools beyond an agent's allowlist.
- Quotas hold under concurrency, retries and recovery.

## 10. Tests

| Suite | Result |
|---|---|
| API | 415 passed |
| Worker | 532 passed, 5 skipped (live tests skip when a model or tool is absent) |
| Web unit tests | 84 passed |
| e2e smoke | 14 passed |
| e2e multimodal (mock) | 4 passed |
| e2e real-model multimodal (opt-in) | 1 passed (1.7 min) |
| Production build | passes |

## 11. Screenshots and recordings

Screenshots are in `docs/release/screenshots/`:

- `multimodal-*.jpg`: Files, builder document node, run file dialog, media
  event, providers, usage. These are from the mock stack.
- `real-*.jpg`: real models — capability matrix, vision output, retrieval
  citations, document evidence, transcript, usage.

No screen recordings were made.

## 12. Limitations

- **Synthetic evaluation.** Evaluation and demos use synthetic inputs and
  small samples. Real-world accuracy is unmeasured.
- **Hosted providers.** OpenAI, Anthropic and Gemini support is implemented
  and tested against an emulator. **Live connectivity was verified only for
  an OpenAI-compatible endpoint** (local Ollama `/v1`). No paid key was used.
- **Audio.** Transcription only. There is no native audio understanding,
  diarization or emotion analysis.
- **Embeddings.** Text only. There are no cross-modal embeddings, and no
  embeddings through BYOK keys (hosted only).
- **Latency.** Figures are from an M3 Pro GPU. CPU-only free-tier VMs are
  unmeasured and will be slower.
- **Spend figures.** Spend on BYOK keys is Stagehand's estimate; the
  provider's invoice is authoritative.
- **Containers.** Multimodal workflows were not run end to end in
  containers. Only the media tooling was verified inside the image.
- **Deployment.** Nothing is deployed. The free-tier plan relies on Oracle
  Always Free capacity, which is reportedly hard to obtain.

## 13. Documentation

- [../workflows/multimodal.md](../workflows/multimodal.md)
- [quotas.md](quotas.md)
- [security.md](security.md)
- [../deployment/self-hosting.md](../deployment/self-hosting.md)
- [../deployment/free-tier.md](../deployment/free-tier.md)
- `apps/worker/evals/multimodal/README.md`
- [HANDOFF.md](HANDOFF.md) (phase log)

## 14. Commits (local, branch `enhancement-iii`, not pushed)

| Commit | Phase |
|---|---|
| `8bb3ed8` | 39: capability registry and content parts |
| `b3f029c` | 40: secure ingestion |
| `fd93b55` | 41: vision |
| `02389a9` | 42: documents |
| `ec3712a` | 43: speech |
| `6137b97` | 44: retrieval |
| `51b26a4` | 45a: BYOK |
| `15dcb57` | 45b: quotas |
| `3dc07cf` | 45c: resource routing |
| `b915023` | 46: cross-modal DAG |
| `1e03b85` | 47: evaluation |
| `21dfba5` | 48: reference workflows |
| `200058e` | 49: UI |
| `f5e49ec` | 50: security validation |
| `c1253bc` | 51: final verification |
| `f3fa9fa` | 52: deployment preparation |

The final report and positioning commit follows these.

## 15. Reproduction

```bash
make up                                   # Postgres, Redis, ClickHouse (Docker)
scripts/fetch_whisper_model.sh            # whisper base model, checksum-verified
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:3b && ollama pull qwen2.5vl:3b && ollama pull nomic-embed-text
scripts/dev_stack.sh start                # API :8010, 2 workers, web :5173

cd apps/api && .venv/bin/python -m pytest                       # 415
cd apps/worker && .venv/bin/python -m pytest                    # 532 + 5 skipped
cd apps/web && npm test && npm run build && npm run e2e:smoke
cd apps/web && npx playwright test e2e/multimodal.spec.ts
cd apps/web && E2E_REAL_MULTIMODAL=1 npx playwright test e2e/real-multimodal.spec.ts

cd apps/worker && MODEL_PROVIDER=ollama STRONG_MODEL_NAME=qwen2.5:3b CHEAP_MODEL_NAME=qwen2.5:0.5b \
  .venv/bin/python -m evals.multimodal.run                      # Phase 47 metrics
cd apps/worker && .venv/bin/python demos/run_multimodal_workflows.py --strong qwen2.5:3b --cheap qwen2.5:0.5b
```

## Hosting cost

The expected cost is **$0 per month**: Vercel Hobby for the web app, one
Oracle Always Free Ampere VM for everything else, and no paid model API.
Users who bring their own key pay their provider directly. The only paid
fallback researched (Hetzner CAX21, about €10.49 plus VAT) is over the $10
cap. See [../deployment/free-tier.md](../deployment/free-tier.md).
