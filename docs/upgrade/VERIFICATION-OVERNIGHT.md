# Overnight verification matrix (Phase 65, 2026-12-03)

Every run below happened tonight on the shared development laptop (Apple
M3, macOS) against the final code. Large suites, builds, browser runs and
inference ran one at a time under the shared `heavy` lock
(`/tmp/ai-dev-resource-locks`).

- **New** means it was measured tonight.
- **Reused** means earlier evidence for code that did not change tonight.
- Skipped tests are listed as skipped, never as passed.

## Suites

| Area | Command | Result | |
|---|---|---|---|
| API unit and integration (incl. credential isolation, quota and storage concurrency, security, migrations) | `cd apps/api && pytest -q` | **428 passed, 0 skipped** (26.9 s) | New |
| Worker unit (incl. multimodal processing, BYOK, quotas, trace spill, resource controls) | `cd apps/worker && pytest -q -rs` | **586 passed, 6 skipped** (79 s) | New |
| Web unit | `npm test` | **90 passed** (17 files) | New |
| Type checking | `npm run typecheck`, `npm run typecheck:e2e` | clean | New |
| Production build | `npm run build` (Vite 7.3.8) | built in 1.6 s; entry 285 kB / 92.6 kB gzip | New |
| Browser, full mock-provider suite, workers=1 | `npm run e2e` | **38 passed, 6 skipped** (2.2 min) | New |
| Browser, after the accessibility fix | `SCREENSHOTS=1 npx playwright test multimodal.spec` | 5 passed, 1 skipped | New |
| Browser, judge conflict check | `E2E_REAL_MODEL=qwen2.5:0.5b npx playwright test analysis` | 1 passed (mock workers; no model loaded afterwards) | New |
| Reduced motion | `redesign.spec.ts` "reduced motion: the hero shows its final state without animating" | passed (in the full suite) | New |
| Accessibility (axe-core, WCAG 2.1 A/AA) | `node scripts/a11y-sweep.mjs` on the dev stack, 17 pages × 2 widths (Files and Providers added tonight) | 1 violation found (a scrollable `<pre>` not keyboard-focusable on Providers at 390 px), fixed with two more like it; **re-run: 0 of 34** | New; `evidence/a11y_2026-12-03*.json` |
| Migrations | the API suite's `test_migrations.py` (upgrade → downgrade → upgrade on a scratch DB, one head, every data-dropping downgrade guarded); `alembic current` on the dev DB | passed; dev DB at `0024_trace_event_spill (head)` | New |
| Dependency audit | `pip-audit` (API, worker), `npm audit` | 0 known vulnerabilities in all four scopes | New |
| Secret scan | pattern scan of all tracked files and of the overnight diff (`5ac754a~1..HEAD`); no scanner is installed | 0 in the overnight diff. 12 hits in the tree, all reviewed: synthetic test fixtures for redaction and one e2e-only JWT secret | New |
| Deployment configuration | `docker compose config` for the base, free-tier and cloud files; `check_env.sh` on the template and on a generated env; `bash -n` on `scripts/cloud/*.sh` | all render. In the cloud profile only Caddy publishes ports (80, 443). The template is refused and the generated env accepted | New |

### Skipped, with reasons

| Test | Reason |
|---|---|
| Worker: 5 live tests (`STAGEHAND_LIVE_VISION`, `STAGEHAND_OLLAMA_MODEL`) | Opt-in real-model tests; not re-run (see "Real inference") |
| Worker: `test_media_limits.py:61` (processor `RLIMIT_AS`) | The memory limit is enforced on Linux only. **Unverified until it runs in the Linux worker container** |
| Browser: `journey`, `real-model` ×2 | Opt-in real text models. Not re-run: tonight's model-path changes are off by default locally (Phase 58) or apply only to uploaded content (Phase 54) |
| Browser: `real-multimodal` | Opt-in; loads the 3.2 GB vision model. Skipped on the shared machine (swap nearly full all night) |
| Browser: `perf` | Needs a quiet machine; the load average was 4 to 8 |
| Browser: `screenshots` (release set) | Not regenerated; the multimodal screenshots were refreshed instead |

## Real inference (small smoke tests only)

| Check | Result | |
|---|---|---|
| Agent run on `qwen2.5:0.5b` through the dev stack (API → Redis → worker → Ollama), then a replay | completed; 32 input / 9 output tokens; model call 880 ms; replay completed | New |
| Tesseract 5.5.5 OCR on `alert_checkout.png` through the worker's memory-limited runner | WER 0.000, 110 ms | New |
| whisper.cpp on `call_routine.wav` | WER 0.000, 2 segments, English, 496 ms | New |
| Phase 58 Ollama options (`num_ctx`, `keep_alive`) | Off by default locally, so the smoke run used Ollama's own context (4096) and 5-minute keep-alive. That the options are sent when set is covered by a unit test with a patched transport. **Not verified against a live Ollama with the options set** | |
| Multimodal evaluation: OCR CER 0.0028, transcription WER 0.02, retrieval 1.0, vision 5/6, invoices 1.0 | Earlier tonight the raw result files were re-read and these figures checked | Reused (Phase 52; synthetic datasets, this laptop) |
| Model switch latency 6.6 to 20.5 s | see `docs/scheduling.md` | Reused |

## Not done tonight (deferred)

| Item | Why | When |
|---|---|---|
| Docker image builds (API, worker) and an image-level `pip-audit` | The shared 2.9 GB Docker VM OOM-killed containers during earlier builds | On the deployment host ([security.md](../security.md) has the commands) |
| A live ClickHouse kill test | Restarting shared infrastructure is out of bounds; covered with fault-injection doubles | On the deployment host |
| ARM64 cloud hardware, CPU-only latency | No VM was provisioned (not authorised) | Deployment milestone |
| Vercel rewrite behaviour (`Set-Cookie`, body size, timeout) | Needs a preview deployment | [upgrade-runbook.md](../deployment/upgrade-runbook.md) §4.5 |
| Browser load timings | Machine not quiet | Any quiet run of `npm run e2e:perf` |
