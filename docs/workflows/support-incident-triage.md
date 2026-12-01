# A. Support Incident Triage

**Problem.** Support messages arrive unlabeled. Technical incidents need an
engineering ticket and an on-call page; billing issues need a billing ticket;
everything else needs a friendly reply. Misrouting is costly: a missed page
for an outage, or a duplicate ticket after a retry.

## Graph

```mermaid
flowchart LR
  in[Support message] --> classify["Classify<br/>agent · adaptive model<br/>JSON {queue, severity, summary}"]
  classify --> route{"Route by queue"}
  route -- technical --> component["Affected component<br/>agent · cheap"]
  route -- technical --> impact["Impact<br/>agent · cheap"]
  component --> tech_ticket["Engineering ticket<br/>mock_create_ticket (idempotent)"]
  impact --> tech_ticket
  tech_ticket --> notify["Page on-call<br/>mock_send_notification"]
  route -- billing --> billing_ticket["Billing ticket<br/>mock_create_ticket"]
  route -- "account / other (default)" --> reply["Draft reply<br/>agent · cheap"]
  notify --> out[Result]
  billing_ticket --> out
  reply --> out
```

**Platform features in play:**

- **Adaptive model routing.** `classify` uses the `adaptive` policy, and every
  decision is recorded in a `routing_decision` trace event.
- **Structured output.** `classify` returns JSON; downstream templates read
  `json.queue`.
- **Conditional routing** on `json.queue`, with a default branch; unselected
  branches are skipped and checkpointed as skipped.
- **Parallel extraction.** `component` and `impact` run concurrently, and
  `tech_ticket` waits for both (fan-in).
- **Retries and fallback.** `classify` retries twice, then falls back to the
  strong model.
- **Idempotent ticket** via the transactional receipt. The notification is
  non-idempotent and reconciliation-guarded.
- **Evaluation.** Each run is evaluated through `POST /runs/{id}/eval` with
  `tool_usage` against the tools its **true** queue requires. That quality
  score is the feedback the adaptive router learns from.

## Expected behavior

| True queue | Branch | Side effects |
|---|---|---|
| technical | technical | 1 engineering ticket + 1 page |
| billing | billing | 1 billing ticket |
| account / other | general | none (reply only) |

## Actual behavior (8 synthetic messages, run 2026-12-01)

| True queue | Predicted | Classify model | Branch | Side effects | `tool_usage` score | Latency |
|---|---|---|---|---|---|---|
| technical | account | 0.5B | general | — | 0.0 | 10.1 s |
| technical | technical | 3B | technical | ticket + page | 1.0 | 11.0 s |
| billing | billing | 3B | billing | ticket | 1.0 | 9.6 s |
| billing | account | 3B | general | — | 0.0 | 9.0 s |
| account | account | 0.5B | general | — | 1.0 | 2.2 s |
| other | account | 0.5B | general | — | 1.0 | 0.6 s |
| technical | account | 0.5B | general | — | 0.0 | 0.7 s |
| billing | billing | 3B | billing | ticket | 1.0 | 7.4 s |

- **Every run completed** (8/8). There were **0 duplicate tickets**, and every
  side effect has a `succeeded` receipt.
- **Queue accuracy was 4/8.** Three of the four errors came from the 0.5B
  model, which labeled technical incidents as `account`. One came from the 3B
  model ("invoice shows the wrong company name" → `account`, which is
  defensible).
- **The router was in cold start.** It tries the cheap model first, then
  alternates by UCB score, so 8 runs on one route are almost all exploration.
  The misroutes are exactly what the `tool_usage` evaluation scored 0 (a
  missing ticket and page), and those scores feed the router's reward. The
  offline study in [experiments.md](../experiments.md) shows that with more
  traffic UCB sends most classification to the 3B model (93%).
- **Latency.** The first runs include model load time. Technical runs execute
  `component` and `impact` in parallel.

## Failure scenarios

- **Provider error.** `classify` retries, then falls back to the strong model.
  The trace shows `retry_scheduled` and `fallback_used`.
- **Worker crash after the ticket commits.** The receipt is reused, and no
  second ticket is created (tested in `test_idempotency.py`).
- **Lost notification response.** The run pauses in `needs_reconciliation`
  until an operator confirms ([tool-idempotency.md](../tool-idempotency.md)).
- **Unparseable `classify` output.** `json.queue` is missing, so the default
  `general` branch is taken. That is safe: a reply is drafted and no side
  effects happen.

## Limitations

- **Small sample.** 8 synthetic messages are a demonstration, not an accuracy
  benchmark.
- **Severity has no effect.** The small models labeled almost everything
  `high`, and severity drives no branch here.
- **Weak extraction.** The component and impact extractions are not evaluated
  separately.
