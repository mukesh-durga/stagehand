# Release package (Phase 26)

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
| [evidence/](evidence/) | Upgrade rehearsal results (JSON) |

## Re-running the release checks

```bash
scripts/ci_local.sh                                   # lint + all suites (+ E2E=1 for the browser suite)
WORKTREE=1 scripts/clean_install_check.sh             # fresh install of the working tree
apps/api/.venv/bin/python scripts/upgrade_check.py --from main
apps/api/.venv/bin/python scripts/upgrade_check.py --from runtime-hardening --old-worker
scripts/container_smoke_check.sh                     # built images, from .env.example, docker stop mid-run
```

All of them use isolated databases and Redis logical DBs, and clean up after
themselves. They need Stagehand's own Postgres and Redis containers running.
They touch no other containers.
