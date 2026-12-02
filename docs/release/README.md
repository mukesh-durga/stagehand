# Release package (Phase 37)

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
| [evidence/](evidence/) | Upgrade rehearsal results and frontend measurements (JSON) |
| [screenshots/](screenshots/) | Every page of the redesigned app, captured by `e2e/screenshots.spec.ts` on the isolated E2E stack (synthetic data) |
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
```

All of them use isolated databases and Redis logical DBs, and clean up after
themselves. They need Stagehand's own Postgres and Redis containers running.
They touch no other containers.

## Publishing the branch (needs the owner's authorization)

Nothing has been pushed. When authorized:

```bash
git push -u origin enhancement-iii                       # 38 commits on top of origin/main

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
