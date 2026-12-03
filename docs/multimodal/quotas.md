# Quotas and resource ownership

Stagehand runs in three resource modes:

| Mode | Who pays for inference | Limits |
|---|---|---|
| Stagehand Free (hosted) | Nobody per call: local open models on the platform's hardware | Daily per-user quotas and a shared platform budget |
| Your own key (BYOK) | You, billed by your provider (OpenAI, Anthropic, Google, or a compatible endpoint) | Your provider's limits, plus an optional daily spend limit that Stagehand enforces; platform infrastructure limits still apply |
| Self-hosted | You run it | Whatever you configure |

Stagehand does not sell, resell or mark up model usage, and there are no paid plans.

## What is limited

Every limit applies per user (`QUOTA_USER_*`) and platform-wide (`QUOTA_GLOBAL_*`). A day is a UTC day, and usage resets at 00:00 UTC.

| Metric | Counted when | Applies to |
|---|---|---|
| `runs` | a run is created: started, replayed or triggered by a webhook | everyone |
| `inference_requests` | each call to a Stagehand-hosted model, including retries and fallbacks | hosted models |
| `tokens` | the worst case is reserved before the call; the actual count is settled after | hosted models |
| `vision_requests` | each hosted-model call with images | hosted models |
| `document_pages` | a page that is OCR'd or rendered for a model; cached pages are free | everyone |
| `audio_seconds` | audio that whisper.cpp actually transcribes; cached transcripts are free | everyone |
| `upload_bytes` | accepted uploads | everyone |
| `byok_spend_microusd` | estimated cost of calls on a credential that has a daily spend limit | that credential |

Separate caps cover concurrency and capacity:

- Concurrent runs: `MAX_ACTIVE_RUNS_PER_USER`, `MAX_ACTIVE_RUNS_PER_WORKFLOW` and `MAX_INFLIGHT_RUNS`.
- Total storage: `QUOTA_GLOBAL_STORAGE_BYTES`, plus the per-user artifact caps.
- Per-run steps, runtime, cost and tokens: the run budget.

Admins are exempt from per-user limits when `QUOTA_EXEMPT_ADMINS=true`. They are never exempt from the global limits.

## How enforcement works

The ledger lives in Postgres, in two tables, `quota_usage` and `quota_reservations` (`apps/*/quota_ledger.py`):

- **Atomic.** A reservation is admitted by one conditional upsert: `used + reserved + amount <= limit`. Concurrent API processes and workers cannot together exceed a limit. A test races 12 connections for 5 slots.
- **All or none.** A call reserves against the user and global scopes inside one savepoint. If either scope refuses, nothing is reserved.
- **Idempotent.** Each reservation has an id, so a repeated reservation is a no-op. Settlement happens exactly once, guarded by the `reserved -> settled` state change.
- **Retries.** Every attempt is a real call and is counted. A failed attempt keeps its request count and releases its tokens.
- **Recovery.** A recovered run re-executes only unfinished steps, so only real calls are counted. A reservation left open by a dead worker is charged in full:
  - when the run finishes, in the same transaction as its terminal state;
  - or by the worker sweep after `QUOTA_STALE_RESERVATION_MINUTES`.

## When a quota runs out

**In the API.** Run creation, replay, webhooks and uploads return HTTP 429 with:

- a `Retry-After` header (seconds until reset);
- a `quota` object with the metric, scope, limit, current use and `reset_at`;
- three options: wait for the reset, connect your own provider key, or self-host.

**In a run.** The run stops before the call reaches any provider. It ends `failed` with `termination_reason = quota_exceeded`, and its message gives the reset time.

`GET /usage/quotas` reports today's use, limits, remaining amounts, the reset time and each credential's estimated spend.

## Costs, stated plainly

- **Hosted models** run locally (Ollama, whisper.cpp, Tesseract). There is no per-call charge, so the cost is reported as `local_compute`, $0.
- **The mock provider** reports simulated prices (`simulated`). No money is involved.
- **Your own key.** Token counts come from the provider when it reports them. Dollar amounts are Stagehand's estimates:
  - OpenAI models in the price table use `price_table`;
  - every other model uses a deliberately high default rate, `byok_default_estimate` (`BYOK_DEFAULT_PRICE_PER_1K`).

  The provider's invoice is authoritative. Stagehand enforces the daily spend limit before each call; the provider does not enforce it.

## Overnight audit changes (Phase 57)

- **Who pays, per call.** Usage rows written by the worker now carry
  `charge_class` (`local_free`, `your_provider`, `platform_provider`,
  `simulated`, `unknown`). Before, only rows rebuilt by the API had it, so
  the Usage page showed real calls as "unclassified" (Q-1).
- **Audio length.**
  - MP3 duration is measured at upload by walking every frame header. A file
    that is not a run of valid MPEG frames is rejected.
  - Ogg (Vorbis or Opus) duration comes from the final page.
  - FLAC without a length is rejected.
  - The length cap and per-second billing therefore apply to every audio
    format (Q-2, Q-7).
- **Failed processing.** Processing that ran and then timed out, crashed or
  was cancelled is charged at the reserved amount. Before, it cost 0 and
  could be repeated. A missing program or a bad input still costs nothing
  (Q-2).
- **Refused calls.** A call refused by a quota settles everything it reserved
  at 0, including the request count (Q-10).
- **LLM-as-judge** (when `JUDGE_MODEL` is set) charges 2 inference requests
  and an estimated token amount to the run owner before calling the hosted
  model. It returns 429 when the quota is exhausted (Q-3).
- **Embeddings.** Each indexing batch and each retrieval query count as one
  inference request. A reused index costs nothing (Q-11).
- **Storage caps.** The per-user count and size caps and the platform storage
  cap are re-checked under a transaction-scoped advisory lock, so concurrent
  uploads cannot overshoot them (Q-6).
- **Personal-key spend limits** are enforced even with `QUOTA_ENABLED=false`
  (B-3).
- **Paid platform inference.** With `QUOTA_ENABLED=true`, the worker refuses
  to start if free calls would go to a platform OpenAI key, unless
  `ALLOW_PLATFORM_PAID_INFERENCE=true` (Q-12).

**Accepted limitation (M-3).** If a worker process dies during OCR or
transcription, its open reservation is charged when the run settles. The
recovered run does the work again and is charged again. The platform did the
work twice; the user is charged for both.

