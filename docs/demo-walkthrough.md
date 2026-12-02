# Demo walkthrough

A 10-minute tour of Stagehand on a local install, with no paid services.
Setup: [release/QUICKSTART.md](release/QUICKSTART.md). With no model
configured, the deterministic mock provider answers. With Ollama configured
(`qwen2.5:0.5b` and `qwen2.5:3b`), agents call real local models.

Screenshots of every step: [release/screenshots/](release/screenshots/).

## 1. Landing page (`/`), 30 s

- The animation is an illustration of a run, and it is labelled as one.
- The numbers below it come from result files in the repository, each with
  its date. The online routing result appears as measured: adaptive routing
  scored **below** always-strong at that horizon.

## 2. Dashboard (`/dashboard`), 1 min

- Service health (API, database, Redis, ClickHouse) is polled live.
- Active runs, recent failures, spend and the run mix come from your own
  account's data. A new account starts empty.

## 3. Builder, 2 min

1. **Templates →** *Support incident triage* (a reference template), or
   **Workflows → New**.
2. Drag nodes from the sidebar, connect them, and select one to configure it.
   Validation runs as you edit; the issues popover lists problems.
3. Press `?` for the shortcuts: duplicate, delete, fit view, run, save.
4. **Run.** Nodes change state live: running, retrying, recovered, skipped
   or failed. Edges animate as the run moves through them.

## 4. Run debugger (`/runs/:id`), 2 min

- The **story** explains why each model, branch or tool was chosen, and
  whether a worker was replaced or a checkpoint reused.
- The **graph**, **timeline** and **model and tool calls** sections show
  tokens, cost and latency per call.
- The **recovery** section shows the recovery timeline. **Replay**, then
  **Compare**: the diff marks each change better or worse.

## 5. Demonstrations (`/demos`), 3 min

| Demo | What to do | What it shows |
|---|---|---|
| A. Incident triage | **Run triage**, then **Run eval** in the debugger | adaptive model choice, conditional branches, an idempotent ticket, evaluation |
| B. Crash recovery | read the dated recording; optionally **Run the runbook (no crash)** | lease fencing, checkpoint reuse, the ticket created once |
| C. Adaptive routing | queue a batch and watch each task's model | UCB choices per task. The measured results are on `/routing` |
| D. Runtime governance | budget stop; start, then cancel; skipped branches | budgets, cancellation, conditional execution, reconciliation |

The browser never kills a worker. To reproduce the crash for real, run the
command on the page. It starts its own API and workers on a private Redis
stream and kills only a worker it started:

```bash
cd apps/worker && .venv/bin/python demos/run_reference_workflows.py --only C
```

This rewrites the C section of `demos/results/reference_runs.json`. To show
the new recording on the page, run
`python3 apps/web/scripts/gen-demo-evidence.py`.

## 6. Model intelligence (`/routing`), 1.5 min

- **Configured models** come from `GET /models`: providers, local Ollama
  models and roles. No keys are shown.
- **Measured comparison** ([routing.md](routing.md)):
  - Offline replay, 82 held-out tasks: the production policy (c = 0.5)
    reached 95.0% of the strong model's quality at −26% latency.
  - Online, 80 real steps, 3 seeds: no learner beat always-strong on reward
    (best 0.826 vs 0.844). The c = 0.5 learners cut mean latency by 27–34%,
    at 0.04–0.09 lower quality.
- **UCB explainer.** A simulation in the browser, labelled as one. Change
  the exploration weight and watch the choices shift.

## What not to say during a demo

- Not deployed, not used in production, no customers.
- No independent penetration test.
- "Adaptive routing beats always-strong" is false online at the horizon
  measured.
- Connectors talk to local **mock** enterprise systems only.
