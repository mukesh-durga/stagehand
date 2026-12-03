# Release candidate preparation tracker (Phases 80–87), 2026-12-03

Release preparation only: no feature work. Nothing is pushed, merged,
deployed, provisioned or bought. Heavy work runs one at a time under the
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
| 82 | Production startup guard, secret scan, dependency audit | done | this commit |
| 83 | Release-candidate validation (suites, browser, real models, a11y) | | |
| 84 | Public presentation review (README, landing, evidence) | | |
| 85 | Deployment readiness (Oracle, existing site, Vercel) | | |
| 86 | Release and deployment runbook | | |
| 87 | Equivalence report and handoff | | |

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

## Lock log

| Time | Operation | Wait | Result |
|---|---|---|---|
| 14:28 | Piper fixtures, first try | 0 s | failed (espeak-ng data path), released |
| 14:29 | Piper fixtures (8 clips) | 0 s | done, released |
| 14:30 | `evals.multimodal.run --only asr` | 0 s | WER 0.02 / 0.10, released |
| 14:58 | OCR of 241 tracked images (tesseract, 1 thread) | 0 s | only `demo@stagehand.local`, released |
