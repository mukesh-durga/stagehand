# Conditional Routing (Router Node)

The router node is **workflow control flow**: it decides *which steps run*.
That is separate from **adaptive model routing** ([evals.md](evals.md)), which
decides *which model* an agent step calls.

## Configuration

```json
{
  "type": "router",
  "config": {
    "branches": [
      {"id": "billing",   "label": "Billing",   "condition": {"field": "json.queue", "op": "eq", "value": "billing", "ci": true}},
      {"id": "technical", "label": "Technical", "condition": {"any": [
          {"field": "json.queue", "op": "eq", "value": "technical"},
          {"field": "json.severity", "op": "gte", "value": 8}]}}
    ],
    "default": "billing",
    "mode": "first_match"
  }
}
```

- **Branch handles.** Each outgoing edge carries `sourceHandle`, the id of the
  branch it leaves from. In the builder, each branch is a separate output
  handle on the router node.
- **Mode:**
  - `first_match` (default) takes the first branch whose condition is true;
  - `all_matches` fans out to every true branch.
- **Default.** `default` is taken when nothing matches. With no default, the
  run fails with "no branch matched".
- **Backward compatible.** A router **without `branches`** keeps the original
  pass-through behavior: every outgoing edge is active.

## Condition language (no `eval`, no regex)

```
condition := {"all": [...]} | {"any": [...]} | {"not": condition}
           | {"field": "dotted.path", "op": OP, "value": JSON, "ci": bool}
OP := eq neq gt gte lt lte in not_in contains not_contains starts_with ends_with exists not_exists
```

- **Fields.** `field` is a dotted path into the router's input (the upstream
  step's output). Examples: `text`, `json.label`, `items.0.id`.
- **Missing paths** compare false; `not_exists` matches them.
- **Ordering ops** compare numbers only; numeric strings are accepted.
- **`ci: true`** makes string comparisons case-insensitive and trimmed.
- **Limits:** depth ≤ 5, ≤ 50 clauses, path ≤ 200 characters, values ≤ 2 KB.
- **Validated twice.** The API checks conditions when a workflow is saved
  (400 on error), and the worker checks again at run time. Both copies of the
  validator pass the same vectors in `infra/condition_vectors.json`.

## Execution semantics

- **Activation.** When a router finishes, the edges of its selected branches
  become active and all its other edges become inactive.
- **Readiness.** A node is decided once **all** its predecessors have finished
  or been skipped:
  - it **runs** if at least one incoming edge is active;
  - otherwise it is **skipped**. Skips propagate down chains, so a step whose
    only input was skipped is skipped too.
- **Conditional fan-in.**
  - a join node receives input only from active predecessors (keyed by
    predecessor id when there are several);
  - routers are transparent: downstream steps receive the router's own input.
- **Final output.**
  - non-skipped output nodes produce the run output;
  - if every output node was skipped, the run output is
    `{"skipped_outputs": [...]}`.
- **Checkpoints.**
  - The routing decision (`selected`, per-branch `evaluations`,
    `default_used`) is stored in the router's checkpoint.
  - Recovery **replays that decision** rather than re-evaluating it.
  - Skipped steps are checkpointed with status `skipped`.
- **Trace.** `branch_selected` (with the selected branches and per-branch
  evaluations) and `node_skipped` for each skipped step. Run comparison shows
  `success` vs `skipped` per node and the branch each run took.

## Interactions (tested)

`apps/worker/tests/test_router.py`, `apps/api/tests/test_router_validation.py`
and `test_diff.py` cover:

| Interaction | Behavior |
|---|---|
| Parallel branches (`all_matches`) | Selected branches run concurrently; fan-in gets only active inputs |
| Budgets | All branches draw from one ledger; the second branch is refused when the budget is spent |
| Crash recovery | A crash after the router and a side effect: the decision is reused (router attempt_count stays 1), skips are preserved, and exactly 1 ticket exists |
| Tool idempotency | Side effects on the selected branch go through the receipt guard |
| Replay | Same input, same routing decision and output (routing is deterministic) |
| Comparison | The diff shows per-node `success` vs `skipped` across runs that took different branches |
| Validation | Unknown ops, bad paths, unknown handles, bad defaults, duplicate ids and bad modes are rejected at save time |
