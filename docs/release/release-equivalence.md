# Release equivalence report (Phase 87), 2026-12-03

Compares the sanitized release candidate `release/multimodal-runtime` with
the original development branch `enhancement-iii` at `bcd192d` (also tag
`backup/enhancement-iii-2026-12-03`, local only). Commands are given so the
result can be checked again.

## How the release branch was built

- **Base:** `591f9d1`, which is `origin/main` and the live `refs/heads/main`
  (checked with `git ls-remote origin`). Public history is unchanged and the
  release branch is a fast-forward of it.
- **Replay:** `scripts/release/sanitize_history.py` re-created each of the 97
  unpushed development commits with the same message, author, committer and
  dates, and the same tree minus the 15 paths in
  [public-release-exclude.txt](public-release-exclude.txt). Any blob that
  ever sat at those paths is also refused anywhere else in a tree.
- **Result:** 96 commits. `42a1268` ("Add the supplied design references")
  became empty and was dropped. The 45 commits before it kept their original
  identifiers (same tree, same parent). The mapping is in
  [history-map.tsv](history-map.tsv). The replay is deterministic: run twice,
  it gave the same tip, `2583993`.
- **Then:** Phases 80–87, as new commits on top.

**Trade-off.** History is preserved commit by commit, rather than squashed.
The cost: from the Phase 43 commit (speech node) until Phase 81, the
replayed commits have no WAV files, so the speech tests and the speech
evaluation cannot run when those intermediate commits are checked out.
Commit identifiers quoted in older documents refer to the development branch;
`history-map.tsv` translates them.

## Restricted assets are unreachable

| Check | Command | Result |
|---|---|---|
| Restricted blobs (all versions of the 15 paths in the development range) reachable from the release branch | `git rev-list --objects release/multimodal-runtime` ∩ the 15 blob ids | **0 of 15** |
| Restricted paths in any reachable commit | `git log release/multimodal-runtime -- docs/design-references` | none |
| Paths in the unpushed range | `git log origin/main..release/multimodal-runtime --name-only` | no `design-references`; the only WAV paths are the nine Piper clips |
| Every replayed commit equals its original apart from the 15 paths | `git diff --name-only <orig> <sanitized>` for each pair in `history-map.tsv` | no other difference |
| Secrets in reachable history | `scripts/release/scan_secrets.py` | synthetic fixtures only ([validation](release-candidate-validation.md)) |

## Every difference from the development branch

`git diff --name-status bcd192d release/multimodal-runtime`: 63 files. All of
them fall into the permitted categories.

| Category | Files |
|---|---|
| **Restricted assets removed** | `docs/design-references/21.jpeg` … `27.png` (7) |
| **Replacement test fixtures** (Piper, public-domain-trained voice; same paths) | `apps/worker/demos/media/call_routine.wav`, `call_urgent.wav`; `apps/worker/evals/multimodal/data/asr_0.wav` … `asr_4.wav`; `apps/worker/tests/data/support_call.wav`; new `apps/worker/worker/ai/data/probe_speech.wav`; generator `scripts/fixtures/speech_fixtures.py` and manifest `speech_fixtures.json`; `evals/multimodal/data/references.json` (the speech entries) |
| **Fixture plumbing** (no more macOS `say`) | `apps/worker/worker/media/samples.py` (generator removed), `apps/worker/worker/ai/probe.py` (reads the packaged clip, so it runs on Linux), `apps/worker/evals/multimodal/dataset.py` (indexes the manifest), `apps/worker/demos/multimodal_media.py`; test `apps/worker/tests/test_speech_fixtures.py` |
| **Updated benchmark evidence** | `apps/worker/evals/multimodal/results/20261203T193026Z/` (speech re-run); `docs/release/screenshots/real-*.jpg` (6 captures from the real-model browser run) |
| **Release-specific security configuration** | `apps/api/app/core/production_guard.py`, `apps/api/app/main.py` (calls it), `apps/worker/worker/production_guard.py`, `apps/worker/worker/main.py` (calls it), `apps/worker/worker/config.py` (`APP_ENV`, `ALLOW_MOCK_INFERENCE`); tests in both apps; `.env.example` |
| **Necessary release-blocking fixes** | `render.yaml` (`JWT_EXPIRES_MINUTES` 1440 → 15, which production code requires); `.github/workflows/ci.yml` (CI also runs on `release/**`) |
| **Public documentation** | `README.md`, `docs/security.md`, `docs/deployment/self-hosting.md`, `docs/deployment/upgrade-runbook.md`, `docs/design-review/README.md`, `docs/design-review/reference-analysis.md`, `docs/multimodal/HANDOFF.md`, `apps/worker/evals/multimodal/README.md`, `apps/worker/tests/data/README.md`, `docs/release/*` (asset inventory, exclusion list, third-party assets, speech fixtures, validation, runbook, history map, this report), `docs/upgrade/PROGRESS-RELEASE.md`; release tools `scripts/release/sanitize_history.py`, `scan_secrets.py` |
| **Web app** | `apps/web/src/features/public/landing/visuals.tsx`: one added source comment, no code change |

## Source equivalence

- **Web app:** identical to the development branch apart from one comment
  line (`git diff bcd192d release/multimodal-runtime -- apps/web/src`). The
  production build's entry chunk is the same size (292.0 kB, 94.7 kB gzip).
- **API and worker packages:** `git diff --stat bcd192d
  release/multimodal-runtime -- apps/api/app apps/worker/worker` lists eight
  files, all in the table above (start-up guard, fixture plumbing). No
  route, model, migration, engine or provider code differs.
- **Migrations, infrastructure, compose files, Dockerfiles, web e2e specs:**
  identical. No test assertion was weakened; the only test changes are new
  test files.
- **Everything else** is byte-identical by construction, because each
  replayed tree equals its original minus the 15 paths.

## Changes after the accepted candidate (Phase 88)

The candidate accepted at `636306d` was published with these additions,
all in permitted categories. None touches application code.

| Commit | File | Why |
|---|---|---|
| `1ad860f` | `apps/web/vercel.json` | Opts this one branch out of Vercel's automatic preview deployments, so publishing it did not deploy it |
| `c10310a` | `.github/workflows/ci.yml` | Shows skip reasons and proves the Linux-only memory-limit test runs |
| `dc7c683` | `apps/worker/tests/test_trace_spill.py` | The first remote CI run found a test that assumed `CLICKHOUSE_ENABLED=true`; it now pins its settings, plus a test for the disabled path |
| later | `docs/` | Publication record, runbook, tracker, handoff |

The restricted-asset checks above were re-run on the pushed commit: 0 of 15
restricted blobs reachable. See [publication.md](publication.md).
