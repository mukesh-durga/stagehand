# Release package (Phase 37, final debugging pass)

| Document | For |
|---|---|
| [RELEASE_NOTES.md](RELEASE_NOTES.md) | What changed, what was verified, known limitations |
| [MIGRATION.md](MIGRATION.md) | Upgrading an existing installation from `main` or Program I; rollback |
| [QUICKSTART.md](QUICKSTART.md) | From a clean checkout to a live run, locally and free |
| [benchmark-limitations.md](benchmark-limitations.md) | What each measured number can and cannot support |
| [PR_DESCRIPTION.md](PR_DESCRIPTION.md) | Pull request text (the PR is not opened; that needs authorization) |
| [../release-readiness.md](../release-readiness.md) | Verification matrix and what remains before a public deployment |
| [../runbooks.md](../runbooks.md) | Operational runbooks |
| [../security.md](../security.md#remaining-risks-before-a-public-deployment) | Security limitations |
| [../deployment.md](../deployment.md#prerequisites-added-by-the-runtime-hardening-and-program-ii-releases) | Deployment prerequisites |
| [REAL_INFERENCE.md](REAL_INFERENCE.md) | What was run on local Ollama models, what it showed, and what it does not show |
| [evidence/](evidence/) | Upgrade rehearsal results, frontend measurements and real-inference results (JSON) |
| [../design-review/](../design-review/README.md) | The design refinement done after this package: reference analysis, before-and-after screenshots at three sizes, recordings, accessibility and performance results. **The current interface is shown there**; the screenshots and recordings below predate it |
| [../design-review/multimodal-refinement/](../design-review/multimodal-refinement/README.md) | The multimodal and own-key screens before and after their refinement, with validation results |
| [asset-inventory.md](asset-inventory.md) | Every tracked image, recording and audio file by origin, and what to keep out of a public branch |
| [screenshots-final/](screenshots-final/) | The app before the design refinement, on real local inference, captured by `apps/web/scripts/capture-evidence.mjs` |
| [recordings/](recordings/) | Browser recordings (`.webm`): landing animation, a live real-model run, the recovery demo |
| [screenshots/](screenshots/) | Every page of the app before the design refinement, captured by `e2e/screenshots.spec.ts` on the isolated E2E stack (synthetic data) |
| [../demo-walkthrough.md](../demo-walkthrough.md) | A 10-minute tour, with the demo commands |
| [../../CONTRIBUTING.md](../../CONTRIBUTING.md) | How changes are made and checked |

## Re-running the release checks

```bash
scripts/ci_local.sh                                   # lint + all suites (+ E2E=1 for the browser suite)
WORKTREE=1 scripts/clean_install_check.sh             # fresh install of the working tree
apps/api/.venv/bin/python scripts/upgrade_check.py --from main
apps/api/.venv/bin/python scripts/upgrade_check.py --from runtime-hardening --old-worker
scripts/container_smoke_check.sh                     # built images, from .env.example, docker stop mid-run
cd apps/web && npx playwright test                    # full browser suite (isolated stack, ports 8012/5174)
PERF=1 npx playwright test e2e/perf.spec.ts           # frontend measurements -> evidence/frontend_perf.json
SCREENSHOTS=1 npx playwright test e2e/screenshots.spec.ts
E2E_REAL_MODEL=qwen2.5:0.5b npx playwright test real-model journey   # real Ollama in the browser

# Real local inference against the running dev stack
scripts/dev_stack.sh start                            # API :8010, 2 Ollama workers, web :5173
cd apps/worker && .venv/bin/python demos/validate_real_inference.py
cd apps/web && node scripts/inspect-ui.mjs --out /tmp/ui --email <account> --password <pw>
```

All of them use isolated databases and Redis logical DBs, and clean up after
themselves. They need Stagehand's own Postgres and Redis containers running.
They touch no other containers.

## Publishing the branch (needs the owner's authorization)

Nothing has been pushed. When authorized:

```bash
git push -u origin enhancement-iii                       # 39 commits on top of origin/main

# CI runs on push for this branch (.github/workflows/ci.yml)
gh run list --branch enhancement-iii --workflow ci --limit 1
gh run watch "$(gh run list --branch enhancement-iii --workflow ci --limit 1 --json databaseId -q '.[0].databaseId')" --exit-status
gh run view --log-failed                                  # only if a job failed

# Optional: open the pull request as a draft (does not merge)
gh pr create --draft --base main --head enhancement-iii \
  --title "Runtime hardening, enhancement programs II and III (release candidate)" \
  --body-file docs/release/PR_DESCRIPTION.md
gh pr checks --watch
```

CI has never run on GitHub for this work, so the first run may need fixes
that local CI cannot reveal:
- runner images;
- the Playwright Chromium download;
- service-container timing.
