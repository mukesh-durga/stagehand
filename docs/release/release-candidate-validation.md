# Release candidate validation (Phase 83), 2026-12-03

Branch `release/multimodal-runtime` at `fff42bf` (the sanitized history plus
Phases 80–82), checked out in the working tree. Shared development laptop:
Apple M3 Pro, 18 GB, macOS, shared with two other projects. Every heavy step
ran alone under the shared `heavy` lock; Playwright used one worker.
Command output is kept in the session scratchpad; the figures below are
copied from it.

Labels:

- **New**: run on this branch today.
- **Recorded**: earlier evidence for code that has not changed since.
- **Skipped**: opt-in or not applicable here.
- **Deferred**: needs the target server or a preview deployment.

## Suites

| Check | Command | Result | |
|---|---|---|---|
| API (unit, integration, security, migrations round trip, quota concurrency, the new start-up guard) | `cd apps/api && pytest -q` | **450 passed, 0 skipped** (29 s) | New |
| Worker | `cd apps/worker && pytest -q -rs` | **608 passed, 6 skipped** (94 s) | New |
| Worker, opt-in live tests | `STAGEHAND_LIVE_VISION=1 STAGEHAND_OLLAMA_MODEL=qwen2.5:0.5b pytest tests/test_byok.py tests/test_document_node.py tests/test_retrieve_node.py tests/test_vision_node.py tests/test_openai_compatible_plugin.py` | **54 passed**: the 5 live tests skipped above, on qwen2.5vl:3b, nomic-embed-text and the OpenAI-compatible path to local Ollama | New |
| Web unit | `npm test` | **116 passed** (22 files) | New |
| Type checks | `npm run typecheck`, `npm run typecheck:e2e` | clean | New |
| Production build | `npm run build` | OK; entry 292.0 kB / 94.7 kB gzip (unchanged since Phase 79) | New |
| Lint, exactly as CI | `ruff check app tests alembic benchmarks` (API); `ruff check worker tests evals demos benchmarks/infra_bench.py benchmarks/legacy_worker.py benchmarks/soak.py` (worker) | pass | New |
| Migrations | API suite's `test_migrations.py` (upgrade, downgrade, upgrade on a scratch DB); `alembic heads` and `alembic current` on the dev DB | one head, `0024_trace_event_spill`; dev DB at head | New |
| Browser, mock providers | `npx playwright test --workers=1` | **38 passed, 6 skipped** (2.8 min) | New |
| Browser, real local models | `E2E_REAL_MULTIMODAL=1 SCREENSHOTS=1 npx playwright test real-multimodal --workers=1` | **1 passed** on the second attempt (1.5 min); see below | New |
| Accessibility (axe-core, WCAG 2.1 A/AA) | `node scripts/a11y-sweep.mjs`, `node scripts/a11y-states.mjs` against the dev stack on this branch | **0 violations** on 32 page/width combinations and 18 opened states | New |
| Speech evaluation | `python -m evals.multimodal.run --only asr` | mean WER 0.02, max 0.10, 5/5 English ([speech-fixtures.md](speech-fixtures.md)) | New |
| Dependency audit | `pip-audit -r <frozen set> --no-deps --disable-pip` (API, worker); `npm audit`, `npm audit --omit=dev` | no known vulnerability in application dependencies. The virtualenvs' own `pip` 26.1.2 has PYSEC-2026-3721 (fixed in 26.2); it is not an app dependency and the images upgrade pip at build | New |
| Secret scan | `python3 scripts/release/scan_secrets.py <ref>` over every blob version and commit message reachable from the branch | every hit is a documented synthetic fixture (redaction and security tests, the browser suite's fake key, storage-key names); no real credential | New |
| Screenshot scan | Tesseract OCR of all 241 tracked images, searched for key formats, connection strings and email addresses | only `demo@stagehand.local` (seeded demo account); no keys, no real addresses | New |
| Deployment configuration | `docker compose config` for base, free-tier and cloud (`--profile app --profile ollama`); `bash -n scripts/cloud/*.sh`; `check_env.sh` on the template | all render. In the cloud profile only Caddy publishes ports (80/tcp, 443/tcp, 443/udp); every service has a memory limit (9.9 GB in total). The template is refused (placeholders) | New |

### The browser suite count

Phase 79 reported 39 passed and 5 skipped because it ran with
`SCREENSHOTS=1`, which turns the release-screenshot capture into a passing
test. Today's run had it off: the same 38 functional tests passed and the
six skips are all opt-in (two real-text-model specs, the journey, the
real-multimodal spec, performance and the screenshot capture).

### The real-model run, both attempts

- **Attempt 1 failed.** The first run (vision triage) was still `running`
  when the spec's 20 s wait for completion expired. The vision model
  (qwen2.5vl:3b, 3.2 GB) was loading cold while the load average was about 7
  and swap was 19.7 of 20.5 GB used by the shared machine. Nothing else
  failed; the spec was not changed.
- **Attempt 2 passed** four minutes later, at load average 3.5. It checked,
  on real local models:
  - vision: the screenshot's error code `5021` and region `eu-west-1`, with
    "image understanding: verified" (8.7 s on qwen2.5vl:3b);
  - retrieval: `runbooks.pdf, page 2`;
  - OCR document extraction: `INV-3317` with page-1 evidence;
  - speech: whisper.cpp transcribed the new Piper `call_urgent.wav` (12.7 s,
    3 segments, 810 ms). The capture also shows the urgent branch taken,
    which the spec does not assert.
- **Node-width and run-tab fixes.** The refreshed captures
  (`docs/release/screenshots/real-*.jpg`) show the 208 px node cards without
  overlap and the run page's tab bar on the section in view, this time with
  real model output.
- Models this session loaded were unloaded afterwards (`keep_alive: 0`);
  Ollama was not restarted.

## Skipped, with reasons

| Test | Why |
|---|---|
| Worker `test_media_limits.py:61` (processor `RLIMIT_AS`) | Linux only. **Unverified until it runs in the Linux worker container**; passing macOS tests say nothing about it |
| Browser `journey`, `real-model` ×2 | Opt-in real text models; not re-run. The text-model path is unchanged since their last pass; the live worker tests above exercised Ollama |
| Browser `perf` | Needs a quiet machine; the load average stayed between 3.5 and 8.6. Last measured in Phase 79 (recorded) |
| Browser `screenshots` (release set) | Not regenerated; the real-model captures were refreshed instead |
| `.webm` recordings in the secret scan | Not OCR'd in Phase 83. **Done in Phase 88**: 123 frames OCR'd and reviewed, no audio tracks; nothing sensitive ([publication.md](publication.md#the-recordings)) |

## Deferred to the target server or a preview deployment

| Item | Why |
|---|---|
| Docker image builds and an image-level `pip-audit` | The shared Docker VM has 2.9 GB and earlier builds were OOM-killed; CI's `docker` job builds both images |
| Running on ARM64 Linux (Ampere A1); CPU-only inference latency there | No VM provisioned (not authorised) |
| The processor memory limit on Linux | see above; run on GitHub's Ubuntu runner in Phase 88 ([publication.md](publication.md#remote-ci)) |
| Vercel rewrite behaviour: `Set-Cookie`, body size, the 120 s proxy timeout, rewrite caching | Not documented by Vercel for external rewrites; test on a preview deployment ([release-runbook.md](release-runbook.md)) |
| A live ClickHouse kill test | Restarting shared infrastructure is out of bounds here |
| Real OpenAI, Anthropic and Gemini accounts | No paid requests; adapters are emulator-tested only |

## Recorded evidence still used (code unchanged since)

- Benchmarks: durability, queue lanes, routing replay
  ([benchmark-limitations.md](benchmark-limitations.md)). Not re-run: no
  runtime code changed.
- Multimodal evaluation except speech (OCR CER 0.0028, retrieval 1.0, vision
  5/6, invoices 24/24): 2026-12-03 runs in
  `apps/worker/evals/multimodal/results/`.
- Frontend performance: Phase 79 (`evidence/frontend_perf.json`).
