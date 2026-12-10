# Release candidate handoff (Phases 80–88), 2026-12-03

**Final cloud-independent validation (2026-12-10):** native ARM64 CI
(free `ubuntu-24.04-arm`) runs both suites and a rehearsal of the cloud stack
(64/64 checks: exposure, TLS, guards, OCR/whisper/RLIMIT in the image, Redis
AOF, worker recovery, backup → fresh volumes → restore incl. the BYOK key,
rollback). It found and fixed three deployment-script defects (missing
Compose profiles broke `restore.sh`; an empty `ACME_EMAIL` stopped Caddy)
and corrected the rollback procedure. CI run
[48533861620](https://github.com/mukesh-durga/stagehand/actions/runs/48533861620)
is green on all 8 jobs. Report, resource table and remaining tasks:
[deployment-validation.md](../release/deployment-validation.md); VM commands:
[release-runbook.md](../release/release-runbook.md#vm-commands-for-the-deployment-session).
**Stagehand is feature-frozen; the next session should be the Oracle
deployment itself.**

**Phase 88 update:** the release branch, and only it, was pushed to
https://github.com/mukesh-durga/stagehand/tree/release/multimodal-runtime
and CI ran on GitHub. Nothing was merged, deployed, provisioned or bought;
`main` is still `591f9d1`. Publication record, CI results, trigger review,
recordings audit and deployment prerequisites:
[publication.md](../release/publication.md). The sections below describe
the candidate as accepted (Phases 80–87). Tracker and lock log:
[PROGRESS-RELEASE.md](PROGRESS-RELEASE.md).

## Repository

| | |
|---|---|
| Development branch | `enhancement-iii` at `bcd192d`, unchanged |
| Backup | tag `backup/enhancement-iii-2026-12-03` → `bcd192d` (local; never push it) |
| Release candidate | `release/multimodal-runtime`; its tip is the Phase 87 commit (`git rev-parse release/multimodal-runtime`) |
| Base | `591f9d1` = `origin/main` = live remote `main`; the release branch is a fast-forward of it |
| History strategy | Filtered replay of the 97 unpushed commits (96 kept, the design-reference commit dropped), then Phases 80–87. See [release-equivalence.md](../release/release-equivalence.md) |
| Exclusion | 0 of the 15 restricted blobs reachable; no `design-references` path in any reachable commit |
| Equivalence | 63 files differ from `bcd192d`, all in permitted categories; web source differs by one comment |

## Redistribution

- The seven design references and concept mockups are excluded from the
  release history.
- The eight macOS-voice clips were replaced with Piper `en_US-ljspeech-medium`
  clips. That voice was trained from scratch on the public-domain LJ Speech
  recordings, and its trainer declares it public domain. The repository is
  MIT, and the GPL on Piper does not cover its output.
- Speech evaluation re-run: mean WER 0.02, max 0.10, 5/5 English, 360–506 ms
  per 4–6 s clip on an M3 Pro. See [speech-fixtures.md](../release/speech-fixtures.md).
- Remaining concerns:
  - Whether a trained model is a derivative of its recordings is unsettled
    law; here every input is public domain or the project's own.
  - Generated PDFs and PNGs are rasterised with a system font (see the asset
    inventory).

## Security

- **Production start-up guard** in the API and worker: loopback BYOK, insecure
  cookies, URLs and CORS, default or low-entropy secrets, malformed keys,
  live Stripe keys and silent mock inference are all refused.
- **Dev stack** now runs without `BYOK_ALLOW_LOOPBACK_ENDPOINTS`.
- **Secret scans:**
  - history scan: synthetic fixtures only;
  - OCR of 241 screenshots: only `demo@stagehand.local`;
  - the six `.webm` recordings were not scanned.
- **Dependency audits:** no known vulnerability in application dependencies.
  The virtualenvs' own `pip` has one advisory; the images upgrade pip at build.
- **BYOK:** user endpoints keep every SSRF check. The OpenAI, Anthropic and
  Gemini adapters are emulator-tested only. The OpenAI-compatible path is
  verified live against local Ollama `/v1`.
- **Remaining:** no independent security test, MFA or plugin sandbox.

## Testing (release branch)

- API 450 passed; worker 608 passed, 6 skipped; the 5 opt-in live tests,
  run separately, passed (54 tests in those files).
- Web 116 passed; type checks and build clean.
- Browser mock suite: 38 passed, 6 skipped (all opt-in).
- Real-model multimodal browser spec: passed on the second attempt. The first
  timed out waiting for a cold vision model under load.
- Accessibility: 0 axe violations (32 page/width combinations, 18 opened
  states).
- **Unverified:** the processor memory limit (Linux only); ARM64; image
  builds; Vercel rewrite behaviour; performance (machine not quiet).
- Details: [release-candidate-validation.md](../release/release-candidate-validation.md).

## Deployment

- **Architecture:** Vercel (existing project) with an `/api` rewrite to one
  Oracle Always Free A1 VM. That VM runs Caddy, the API, the workers,
  Postgres, Redis (AOF), ClickHouse, Ollama, Tesseract and whisper.cpp.
  WebSockets go directly to the VM.
- **Cost:** $0 expected (about $1 with a bought domain). A1 Always Free is
  now 2 OCPU / 12 GB.
- **Existing site:**
  - Render API and Neon are up.
  - The Upstash Redis host is NXDOMAIN on three resolvers, so live streaming
    is broken today.
  - The Vercel build dates from 2026-11-29.
- **Fixed for release:**
  - `render.yaml` `JWT_EXPIRES_MINUTES` was 1440, which the code refuses; set
    to 15.
  - CI now triggers on `release/**`.
- **Runbook:** [release-runbook.md](../release/release-runbook.md), 33 steps.
- **Blockers:**
  - Oracle A1 capacity.
  - An API host name.
  - Owner access to Vercel, Render, Neon and Oracle.
  - Render auto-deploy must be checked before anything reaches `main`.
  - Preview checks of `Set-Cookie`, body size, WebSocket and streaming.
  - Vercel Hobby fair-use wording on proxies.

## Recommendation

**Phase 88: release branch published, remote CI passing, ready for Oracle
deployment validation.** CI run
[47261132742](https://github.com/mukesh-durga/stagehand/actions/runs/47261132742):
all six jobs green, including the Linux memory-limit test and both image
builds (x86-64). Production readiness is not declared: ARM64, the VM and the
Vercel preview checks are still ahead (runbook steps 6–30).

Phase 87 conclusion, kept for the record:
**Ready for GitHub push only, with deployment blockers.** The branch is
clean of restricted assets and secrets, and it passes every suite that can
run here, including the real-model browser test. Production readiness cannot
be declared before the target-server and preview-deployment checks in the
runbook.
