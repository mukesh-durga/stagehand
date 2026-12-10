# Release candidate preparation tracker (Phases 80–88, final validation 2026-12-10)

Release preparation only: no feature work. Phase 88 pushed the release
branch alone (authorised); nothing is merged, deployed, provisioned or
bought. Heavy work runs one at a time under the
shared `heavy` lock (`/tmp/ai-dev-resource-locks`), Playwright workers = 1.

## Refs

| Ref | Commit | Role |
|---|---|---|
| `origin/main` (and live `refs/heads/main`, checked with `git ls-remote`) | `591f9d1` | Last public commit; release base |
| `enhancement-iii` | `bcd192d` | Original development branch, **left unchanged** |
| tag `backup/enhancement-iii-2026-12-03` | `bcd192d` | Local backup of the development head (do not push) |
| `release/multimodal-runtime` | see `git log` | Sanitized release candidate; all release-prep commits go here |

The release branch was built by `scripts/release/sanitize_history.py`
(replay of the 97 unpushed commits, minus the 15 paths in
`docs/release/public-release-exclude.txt`). Its first 96 commits map one to
one onto the development commits ([history-map.tsv](../release/history-map.tsv));
`42a1268` (design references only) became empty and was dropped.

## Phases

| Phase | Scope | Status | Commit |
|---|---|---|---|
| 80 | Inspection, backup tag, sanitized replay, history verification | done | a041177 |
| 81 | Redistribution-safe speech fixtures, speech evaluation re-run | done | 5061a0c |
| 82 | Production startup guard, secret scan, dependency audit | done | fff42bf |
| 83 | Release-candidate validation (suites, browser, real models, a11y) | done | c57306e |
| 84 | Public presentation review (README, landing, evidence) | done | cce152c |
| 85 | Deployment readiness (Oracle, existing site, Vercel) | done | 4709ab6 |
| 86 | Release and deployment runbook | done | aac9c10 |
| 87 | Equivalence report and handoff | done | 636306d |
| 88 | Publication: trigger review, recordings audit, push of this branch only, remote CI, CI-found fix, deployment prerequisites | done | 1ad860f, c10310a, dc7c683, then docs ([publication.md](../release/publication.md)) |
| — | Final cloud-independent deployment validation (2026-12-10; not a development phase): native ARM64 CI, cloud-stack rehearsal, backup/restore/rollback, script fixes | done | 01d85d4, 41d0f1e, 6f80f9c, 3e4b86b, then docs ([deployment-validation.md](../release/deployment-validation.md)) |

## Resume notes

- Work in the main checkout on `release/multimodal-runtime`. The development
  files that the release omits are still in `enhancement-iii` and the tag.
- To rebuild the sanitized base deterministically:
  `git show bcd192d:docs/release/public-release-exclude.txt > /tmp/x &&
  python3 scripts/release/sanitize_history.py --base 591f9d1 --source
  backup/enhancement-iii-2026-12-03 --exclude /tmp/x --branch <new>`
  gives `2583993` again.

## Notes from Phase 82

- Downloading the gitleaks binary was refused by the session's permission
  classifier; the history scan uses `scripts/release/scan_secrets.py`
  (pattern rules, every blob version and commit message) instead.
- `uv pip freeze` lists the virtualenv's own `pip` (26.1.2,
  PYSEC-2026-3721, fixed in 26.2). CI's `pip freeze` leaves it out and both
  images upgrade pip at build time; application dependencies have no known
  vulnerability.

## Phase 83 results so far (release branch at fff42bf)

- API 450 passed / 0 skipped; worker 608 passed / 6 skipped (5 opt-in live,
  1 Linux-only); web unit 116 passed; tsc clean (app, e2e); build OK; CI lint
  commands pass; `alembic heads` = current = 0024; compose base, free-tier
  and cloud render; cloud profile publishes only Caddy 80/443.
- Browser mock suite (workers=1): 38 passed, 6 skipped (all opt-in). Phase
  79's "39 passed, 5 skipped" had SCREENSHOTS=1, which turns the capture into
  a passing test; same 38 functional tests.
- Dev stack restarted on fff42bf **without** BYOK_ALLOW_LOOPBACK_ENDPOINTS
  (14:50).
- Real-multimodal spec, attempt 1 (15:00): failed at the first run (vision
  triage still "running" after the 20 s wait; cold load of qwen2.5vl:3b with
  load average ~7 and swap 19.7/20.5 GB). Not counted as a pass; retry when
  the machine is quieter. Partial screenshot reverted.

## Lock log

Every row took the shared `heavy` lock and found it free (0 s wait). Times
are local completion times from the output files (no lock history is kept).

| Done at | Operation | Result |
|---|---|---|
| 14:28 | Piper fixtures, first try | failed (espeak-ng data path) |
| 14:29 | Piper fixtures (8 clips + probe clip) | done |
| 14:30 | `evals.multimodal.run --only asr` | WER 0.02 / 0.10 |
| 14:40 | OCR of 241 tracked images (tesseract, 1 thread) | only `demo@stagehand.local` |
| 14:41 | API pytest | 450 passed |
| 14:43 | worker pytest | 608 passed, 6 skipped |
| 14:43 | web unit, tsc, build, CI lint | pass |
| 14:48 | Playwright mock suite, workers=1 | 38 passed, 6 skipped (opt-in) |
| 14:49 | Playwright real-multimodal, attempt 1 | failed at the first run (20 s wait, cold vision model under load) |
| 14:53 | Playwright real-multimodal, attempt 2 | passed (1.5 min); models unloaded after |
| 14:54 | worker live vision + OpenAI-compatible tests | 54 passed; models unloaded after |
| 14:57 | axe: 32 page/width combinations, 18 opened states | 0 violations |
| ~15:10 | final tip checks: web unit/tsc/build, API, worker, CI lint | 116 / 450 / 608+6 skipped, clean |
| ~22:29 | Frames from 6 `.webm` recordings, first try | failed (Playwright's bundled Chromium is not installed; nothing ran) |
| 22:30 | Frames from 6 `.webm` recordings (installed Chrome, 1 page) | 123 frames |
| 22:31 | OCR of 123 frames (tesseract, sequential) | only `demo@stagehand.local` and the generated review account |

Phase 88 ran no model inference, no image build and no benchmark locally;
image builds and the Linux tests ran on GitHub's runners. Onboard.dev was
active during this phase (its containers started between about 22:21 and 22:38); Veylattice's
12 containers stayed up.

2026-12-10 (final validation): no lock was needed. The only local Docker
use was two `docker compose config` renders and `caddy validate` in
throwaway containers (`caddy:2.8.4-alpine` and `docker:*-cli` images, a few
seconds each). All builds, test suites and the stack rehearsal ran on
GitHub's runners. No local inference, image build or benchmark. Machine
load 3–5.5 (other projects active); no other project's container or process
was touched.
