# Dynamic agents: model-selected tool calls

An agent node has two execution modes:

| `executionMode` | What happens |
|---|---|
| `single` (default) | One model call. The workflow graph decides which tools run, through explicit tool nodes. |
| `tools` | A bounded loop. The model decides, at run time, which of the agent's **allowed** tools to call and with which arguments. It sees each result before it decides again. |

Code: [`agent_loop.py`](../apps/worker/worker/engine/agent_loop.py) (loop),
[`agent_node.py`](../apps/worker/worker/engine/nodes/agent_node.py) (model calls with retries, fallback and metering),
[`tool_node.run_tool_call`](../apps/worker/worker/engine/nodes/tool_node.py) (the same tool path that tool nodes use).
Builder: [`AgentToolsEditor.tsx`](../apps/web/src/features/builder/AgentToolsEditor.tsx).

## The loop

```text
model call (tool definitions offered)
  ├─ final answer            -> done
  ├─ invalid action          -> corrective message, try again (bounded)
  └─ tool requests           -> save the decision (with call indices)
        for each request:
          not on the allowlist -> rejected, observation "not allowed"
          arguments invalid    -> observation "invalid arguments" (nothing runs)
          identical to an earlier successful call -> earlier result reused
          otherwise            -> run_tool_call(call_index=i): retries, timeout,
                                  receipts for side effects, tool_* trace events
          save the observation
        next model call
```

## Configuration

Set in the builder ("Execution mode → agent with tools") or in the graph JSON. The API rejects invalid values when the workflow is saved.

| Field | Default | Range / values | Meaning |
|---|---|---|---|
| `allowedTools` | — (required) | names from the tool catalog | The only tools this agent may call. Fixed when the workflow version is saved. |
| `maxIterations` | 4 | 1–12 | Model calls in the loop, including the final one. |
| `maxToolCalls` | 4 | 1–20 | Tool calls executed by the loop. |
| `maxAgentTokens` | none | 1–1 000 000 | Token cap for this node's model calls (the run budget still applies). |
| `agentTimeoutMs` | 120 000 | 1000–600 000 | Wall-clock deadline for the loop. |
| `onLimit` | `final_answer` | `final_answer`, `fail` | On reaching a limit: one last call without tools, or fail the step (`agent_limit`). |
| `toolCallMode` | `auto` | `auto`, `native`, `structured` | Native provider tool calling, or a validated JSON action. `auto` uses native when the provider supports it. |

The run-level limits (budget, max steps, max runtime, cancellation) apply to every model and tool call inside the loop.

## Safety properties

- **Allowlist.** The model can only *request* a tool. The loop checks each request against the allowlist saved with the workflow version. Model output cannot change that list. A request outside it is never executed: it is traced as `tool_request_rejected`, and the model is told the tool is not allowed. After two such requests, the step fails with `agent_policy_violation`.
- **Arguments.** Each tool's input schema validates its arguments, which are also capped at 16 KB, before anything runs. Invalid arguments come back to the model as an observation. They don't crash the step.
- **Available tools.** The same catalog as tool nodes, which has no shell, code execution or unrestricted network tool. Phase 16 added two read-only local tools, `kb_search` (a 10-article knowledge base) and `order_lookup` (5 mock orders). Both use bundled JSON files.
- **Observations** are capped at 4000 characters before the model sees them.
- **No hidden reasoning is requested or stored.** The loop keeps and traces only operational data: tool requests, arguments, observations and the final answer. Free-form text that a model writes alongside tool requests is dropped.

## Durability

The loop checkpoints inside the step, through fenced writes to `node_executions.checkpoint_json["agent"]`:

1. after each model decision, including the requested calls and their `call_index`;
2. after each tool call, including its observation.

On recovery (worker crash or lost lease), the loop resumes from the saved state and emits `agent_resumed`.

- Calls with a saved observation are not re-run.
- A decided call that had not finished runs again with the **same `call_index` and arguments**. A side-effecting tool therefore deduplicates through its receipt: `(run, node, call_index)` is the receipt identity.
- Only a model call whose decision was not saved is repeated (at-least-once, like any uncertain provider call).

Test: `test_recovery_resumes_agent_loop_without_repeating_tool_calls`. The test crashes after a ticket is created but before its observation is saved. Recovery makes one more model call and creates no second ticket. See invariants I22–I23 in [runtime-guarantees.md](runtime-guarantees.md).

## Trace

| Event | Meaning |
|---|---|
| `model_called` / `model_completed` | Each loop iteration. Metadata includes `iteration`, `tools_offered` and `tool_requests`. |
| `agent_step` | The model's decision: `tool_calls` (with `tools` and `call_indices`), `final` (`forced` if a limit was hit), or `invalid_action`. |
| `tool_called` / `tool_completed` / `tool_failed` | Each executed call, with `call_index` and `agent_call: true`. |
| `tool_request_rejected` | A request that was not executed (not allowed, or over the call limit). |
| `agent_resumed` | The loop resumed from a checkpoint after recovery. |

The live trace panel and the run timeline label these events, for example "step 2 → call order_lookup" and "call #1". The agent's output carries an `agent` summary: iterations, every tool call with its status, termination reason, mode and tokens.

## Do the local models support dynamic tool calling?

Measured with [`evals/agent_probe.py`](../apps/worker/evals/agent_probe.py): 8 tasks, run through the real engine on local Ollama models. Settings: temperature 0, one run per task. Results are in [`evals/results/agent_probe.json`](../apps/worker/evals/results/agent_probe.json).

Every agent was offered the same three read-only tools (calculator, kb_search, order_lookup), so choosing the right one mattered:
- 6 tasks need a tool: order status, two policy questions, arithmetic, comparing two orders, and one task that needs both an order and a policy.
- 2 tasks need no tool, which measures over-calling.

**This is a capability probe, not a benchmark.** With n = 8, a one-task difference is 12.5 points.

| Model | Mode | Used the needed tools (6) | Correct answer (6) | No-tool tasks left alone (2) | Unneeded calls | Rejected / invalid calls | Median latency | Model calls / task |
|---|---|---|---|---|---|---|---|---|
| qwen2.5:0.5b | native | 4 | 3 | 0 | 3 | 0 | 1.1 s | 2.0 |
| qwen2.5:0.5b | structured | 3 | 2 | 1 | 6 | 6 | 2.6 s | 3.9 |
| qwen2.5:3b | native | 5 | 5 | 1 | 1 | 0 | 33.7 s | 1.9 |
| qwen2.5:3b | structured | **6** | **6** | **2** | 0 | 0 | 30.0 s | 2.0 |
| llama3.2:3b | native | 4 | 4 | 0 | 4 | 1 | 7.1 s | 2.0 |
| llama3.2:3b | structured | 3 | 3 | 2 | 0 | 2 | 2.5 s | 1.8 |

"Correct" means the answer states the reference facts. These come from the tools' data, such as "shipped", "30", "600", "1603", "310.75", or "delivered" and "7".

**What this shows**

- **All three models produce native tool calls through Ollama.** Every run finished within its limits. No run crashed or violated policy, and the loop's guards handled the bad requests. Examples include a 0.5B model inventing order ID `A-1234`, invalid arguments, and requests over the call limit.
- **Native tool calling over-calls.** On the two no-tool tasks, native mode called a tool in 5 of 6 runs; for example, the calculator for "say hello". The structured JSON fallback called a tool in 1 of 6. This is why `toolCallMode` is a per-agent setting, not a fixed default.
- **qwen2.5:3b with structured actions was the only reliable configuration**: 6/6 correct tool sets, 6/6 correct answers, no unneeded calls.
- **qwen2.5:0.5b is not usable as a tool-calling agent.** It picks the wrong tool, writes tool-call markup as its "final answer", and answers questions it did not look up.
- **Multi-tool questions are the weak point.** On "status of A-1003 and how long to report damage", five of six configurations made only one of the two needed lookups. Two answers stated an invented "30 days".
- **The probe also caught a bug in our own tool.** The first run showed `kb_search` ranking by plain word overlap, so the common word "policy" counted as much as the rare word "damaged". It now uses IDF weighting and suffix stemming, with regression tests in `test_tools.py`. The probe was re-run on the fixed tool.
- **Scorer fix.** The two-order check at first accepted any answer that mentioned the order ID, which is part of the question. It now requires the looked-up total. The saved answers were re-scored with `--rescore` (no new model calls).
- **Latency.** At similar token counts (median ~800 in / ~80 out per task), qwen2.5:3b took ~15.6 s per model call and llama3.2:3b ~1.2 s, on this 18 GB Apple-silicon laptop with all layers on the GPU. The cause was not established. Contention is a candidate: later in the session another local project's evaluation was found using the same `ollama serve` (one request at a time), and the probe ran while that evaluation was active. The latency figures may therefore be inflated. The accuracy figures do not depend on timing.

**Recommendation for local use:** qwen2.5:3b with `toolCallMode: structured`, where accuracy matters more than latency. Keep `maxToolCalls` small, and do not rely on small local models to answer multi-part questions completely.
