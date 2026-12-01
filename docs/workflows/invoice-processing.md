# B. Invoice Processing

**Problem.** Pull the vendor, total and due date out of free-text invoices,
cheaply. A small model handles clean invoices. The dangerous failure is not a
crash but a **plausible invented value**: an amount or date that is not in the
document.

## Graph

```mermaid
flowchart LR
  in[Invoice text] --> vendor["Vendor<br/>agent · cheap"]
  in --> total["Total<br/>agent · cheap"]
  in --> due["Due date<br/>agent · cheap"]
  vendor --> ground["Grounding check<br/>field_grounding (deterministic)"]
  total --> ground
  due --> ground
  ground --> check{"All fields grounded?"}
  check -- accept --> out_ok[Accepted result]
  check -- escalate --> strong["Strong re-extraction<br/>agent · strong"]
  strong --> reground["Re-check<br/>field_grounding"]
  reground --> check2{"Grounded now?"}
  check2 -- ok --> out_esc[Escalated result]
  check2 -- review --> out_review["Needs human review<br/>(unverified fields withheld)"]
```

**Platform features in play:**

- **Parallel field extraction.** Three cheap agents run concurrently.
- **Structured output** for each extraction.
- **A deterministic guard tool** (`field_grounding`). Every extracted value
  must appear in the document. Number formats like `1,250.00` and natural
  dates like `15 Dec 2026` are tolerated.
- **Conditional escalation** to the strong model, used only when needed.
- **Human-review routing** when even the strong model can't ground a value.
- **Budget-aware execution:** `max_tokens`.

## How the guard came about (measured)

| Version | Behavior on "Hooli invoice. Amount: see attached. Due: upon receipt." | Mean field accuracy (6 invoices) |
|---|---|---|
| 1. Schema-only check (escalate only if a field is missing or non-positive) | 0.5B invented a total and a due date. The values were well-typed, so **not escalated**, and invented values were passed on | 0.889 |
| 2. + grounding check, escalate if ungrounded | Flagged (`total`, `due_date` ungrounded), escalated, but **the 3B model also invented values** | 0.889 |
| 3. + re-check after escalation, human review if still ungrounded | Escalated → still ungrounded → **sent to review with the values withheld** | **1.0** |

The five clean invoices were accepted on the 0.5B model alone in every
version. The grounding check produced **0 false escalations** on them.

## Actual behavior (version 3, run 2026-12-01)

| Invoice | Path | Field accuracy | Tokens | Latency |
|---|---|---|---|---|
| Northwind (structured) | accepted | 3/3 | 261 | 0.7 s |
| Acme (inline sentence) | accepted | 3/3 | 254 | 0.8 s |
| Globex (natural-language date) | accepted | 3/3 | 222 | 2.1 s |
| Initech (subtotal, tax, total) | accepted | 3/3 | 294 | 1.0 s |
| Hooli (no amount, no date) | escalated → **review** | 3/3 (withheld = correct) | 357 | 2.0 s |
| Umbrella (natural date) | accepted | 3/3 | 245 | 0.8 s |

- **Escalation rate:** 1/6. **Review rate:** 1/6.
- **Invented values passed on: 0.**
- **Budget stop:** the same Northwind document under `max_tokens: 150`
  stopped with `termination_reason = budget_exceeded` after 84 tokens; the next
  call's worst-case reservation didn't fit. No over-spend.

## Failure scenarios

- **An extraction agent fails.** Fail-fast: siblings stop at their next check
  and the run fails with `node_failed`. Replay starts fresh.
- **A model returns non-JSON.** The template renders an empty value, which is
  ungrounded, so the invoice is escalated. That is safe.

## Limitations

- **Small sample.** 6 synthetic invoices.
- **Grounding checks presence, not role.** A total that appears in the text
  but is actually the *subtotal* would pass.
- **Date matching is heuristic.** It requires the year, the day and the month
  (name or number) to all appear.
