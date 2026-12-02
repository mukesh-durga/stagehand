# Contributing to Stagehand

Setup is in the [README](README.md#local-setup) and the
[quick start](docs/release/QUICKSTART.md). This page covers how changes are
made and checked.

## Layout

| Path | What lives there |
|---|---|
| `apps/api` | FastAPI app, SQLAlchemy models, Alembic migrations, API tests |
| `apps/worker` | Run engine, Redis consumer, tools, providers, evals, benchmarks |
| `apps/web` | React app (Vite, React Flow, Zustand, Tailwind), unit and browser tests |
| `infra/` | Postgres, Redis and ClickHouse configuration for `docker compose` |
| `docs/` | Architecture, runbooks, audit, experiments and release material |

## Before you open a pull request

Run what CI runs:

```bash
make up                 # Postgres, Redis, ClickHouse (once)
./scripts/ci_local.sh   # lint, migrations, API + worker + web tests, build, images
E2E=1 ./scripts/ci_local.sh   # also the browser smoke tests
```

If you changed the frontend, also run the full browser suite:

```bash
cd apps/web && npm run e2e   # isolated stack on ports 8012/5174; installed Chrome
```

Run one worker test suite at a time per database: some tests consume every
due run in the shared database.

## Conventions

- **Runs never execute in a request handler.** `POST /run` stores the run,
  publishes a job and returns; the worker does the work.
- **Every run emits trace events.** New node types, tools and providers emit
  their own `*_called` / `*_completed` / `*_failed` events.
- **Tools declare a name, description, input and output schema, timeout and
  executor.** No shell, arbitrary code or unrestricted web access.
- **Secrets stay in `.env`.** Never in code, tests, fixtures or the frontend.
  Model names come from `CHEAP_MODEL_NAME`, `STRONG_MODEL_NAME` and
  `DEFAULT_EVAL_MODEL_NAME`.
- **Migrations are additive.** A downgrade that drops data must go through
  `app/db/migration_guard.py`; list what it deletes in
  [MIGRATION.md](docs/release/MIGRATION.md).
- **UI uses the design system.** Tokens, components and states are described
  in [docs/design-system.md](docs/design-system.md) and shown at
  `/design-system`. New pages are lazy-loaded in `App.tsx` and must pass the
  axe check in `e2e/redesign.spec.ts`. Animations are CSS transform or
  opacity and stop under `prefers-reduced-motion`.

## Numbers and claims

Every figure in the UI or docs comes from a result file in the repository,
with its date and machine. Do not add metrics, users, logos, testimonials or
integrations that do not exist.

- The routing page and the demos page read generated modules. Regenerate them
  from the result files rather than editing them by hand:

  ```bash
  cd apps/web
  python3 scripts/gen-routing-evidence.py   # -> src/features/routing/evidence.ts
  python3 scripts/gen-demo-evidence.py      # -> src/features/demos/recorded.ts
  ```

- Frontend measurements: `PERF=1 npx playwright test e2e/perf.spec.ts`.
- Release screenshots: `SCREENSHOTS=1 npx playwright test e2e/screenshots.spec.ts`.
- Simulations must be labelled as simulations on the page.

## Shared machines

`make restart` and `make nuke` stop the infrastructure containers, and `nuke`
deletes their volumes. Do not run them on a machine where other people's
data lives in those containers. The browser tests and benchmarks use their
own database, Redis DB and ports, so they do not need either.

## Commits

One scoped change per commit, with a message that says what changed and why.
Update the README or the relevant doc when setup or behaviour changes.
