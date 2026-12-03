# Reference Workflows

Three workflows that show what Stagehand adds beyond chaining LLM calls. Each
is a seeded template (gallery → *Reference*). Each was **executed for real** on
2026-12-01 by `apps/worker/demos/run_reference_workflows.py`:

- a real API process and real worker processes;
- A and B use local Ollama models (`qwen2.5:0.5b` cheap, `qwen2.5:3b` strong);
- C uses the mock provider with 1.5 s latency, so a worker can be killed at a
  controlled point.

All inputs are synthetic. Raw results:
`apps/worker/demos/results/reference_runs.json`.

| Workflow | Demonstrates | Headline result (small samples, see each page) |
|---|---|---|
| [Support incident triage](support-incident-triage.md) | adaptive model choice, conditional routing, parallel extraction, idempotent ticket + notification, API evaluation feeding the router | 8/8 runs completed, 0 duplicate tickets; queue accuracy 4/8 during the router's cold start |
| [Invoice processing](invoice-processing.md) | parallel extraction, a grounding guard, escalation, human review, budget stop | 6/6 correct after the guard; 0 invented values passed on; 1/6 escalated (that one also needed review) |
| [Resilient ops runbook](resilient-ops-runbook.md) | worker SIGKILL mid-run, checkpoint reuse, lease fencing, receipt reuse, replay + diff | completed on attempt 2, 1 ticket, only the in-flight step re-ran |

```bash
cd apps/worker   # infra up, `ollama serve` running, models pulled
.venv/bin/python demos/run_reference_workflows.py --cheap qwen2.5:0.5b --strong qwen2.5:3b [--only A B C]
.venv/bin/python demos/run_reference_workflows.py --only C   # C alone: mock provider, no Ollama
```

## Multimodal workflows

Four more templates (gallery → *Multimodal*) combine documents, images, audio
and retrieval. A fifth scenario shows a step moving to the user's own
provider key when the hosted quota is used up. They were run end to end on
local models on 2026-12-03.

See [multimodal.md](multimodal.md).
