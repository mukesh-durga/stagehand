# Multimodal evaluation (Phase 47)

This evaluation measures the multimodal steps (OCR, document extraction,
vision QA, speech-to-text and retrieval) against real local models. Each item
runs through the same node executors a workflow uses: `document`, `vision`,
`transcribe` and `retrieve`.

```bash
cd apps/worker   # infra up, Ollama running with qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text
.venv/bin/python -m evals.multimodal.dataset      # regenerate data/ (images, PDFs, references); already committed
MODEL_PROVIDER=ollama STRONG_MODEL_NAME=qwen2.5:3b CHEAP_MODEL_NAME=qwen2.5:0.5b \
  .venv/bin/python -m evals.multimodal.run [--only ocr,asr,retrieval,vision,invoices]
```

How the runner behaves:

- All database writes happen in one transaction, which is rolled back at the
  end.
- Artifacts go to a temporary directory.
- Models are unloaded after each task group.

Each run writes `results/<UTC>/raw.jsonl`, with one line per item that
includes the model's actual output. Alongside it are `summary.json` and
`summary.md`.

## What the data is

Every input is **synthetic**. It was generated from text we wrote, so every
answer is known exactly (see `data/references.json`). The data is 27 files,
about 0.9 MB:

| Task | Items | Varies |
|---|---|---|
| OCR | 6 PNGs | noise, rotation (±1.5°), font size, background |
| Invoices | 6 PDFs: 3 with a text layer, 3 scanned (image only) | 4 genuinely absent fields (PO number, date); one total on page 2 |
| Vision QA | 6 PNGs | alert text, bar charts (max/min), colour, shape |
| Speech | 5 WAVs, one Piper voice trained on public-domain recordings ([provenance](../../../../docs/release/speech-fixtures.md)) | speaking speed (length scale 0.97–1.06) |
| Retrieval | 3 policy PDFs (9 pages), 9 questions | each question has exactly one relevant page |

These results show that the pipeline and the models work on clean, controlled
inputs. They **do not** measure accuracy on real-world scans, phone photos or
noisy recordings, which are harder.

## Results (2026-12-03)

The host was an Apple M3 Pro with 18 GB RAM, running Ollama 0.40.18. The models
were:

- qwen2.5:3b (`357c53fb659c`), for text extraction
- qwen2.5vl:3b (`fb90415cde1e`), for vision
- nomic-embed-text (`0a109f422b47`), for embeddings
- whisper.cpp `ggml-base.bin`, for speech
- Tesseract, for OCR

The figures come from two runs:

- `results/20261203T055645Z`: OCR, speech and retrieval.
- `results/20261203T060024Z`: vision and invoices.

During the second run, an unrelated 4.7 GB model (qwen2.5-coder:7b) was loaded
by another client on the same machine. Its latencies are therefore pessimistic.

| Task | Metric | Result |
|---|---|---|
| OCR (Tesseract) | character error rate, mean / max | **0.0028 / 0.0169**; about 100 ms per image |
| Speech (whisper.cpp base) | word error rate, mean / max | **0.02 / 0.10**; 5/5 detected as English; real-time factor 0.079. Re-measured on the replacement clips, see below |
| Retrieval (nomic-embed-text, pgvector-free cosine) | hit@1, recall@3, MRR | **1.0, 1.0, 1.0** (9 queries) |
| Vision QA (qwen2.5vl:3b) | exact match | **5/6** (0.83); about 1,080 input tokens per image |
| Invoices, mode `auto` | field accuracy / fabricated / evidence | **24/24 fields**, 0 fabricated, 20/20 present fields located; mean 8.0 s |
| Invoices, mode `vision` | same | **24/24**, 0 fabricated, 20/20 located; mean 12.2 s |
| Invoices, mode `combined` | same | **24/24**, 0 fabricated, 20/20 located; mean 27.2 s |

**Speech was re-run on 2026-12-03 (`results/20261203T193026Z`).** The
clips behind the first speech figure were made with macOS system voices, whose
redistribution terms were never confirmed, so they were not published and the
first figure (`results/20261203T055645Z`, also 0.02 / 0.10) describes audio
that is not in this repository. The replacement clips come from
`scripts/fixtures/speech_fixtures.py`. On them whisper.cpp 1.9.5 (`ggml-base.bin`,
4 threads, Apple M3 Pro) transcribed 4 of 5 clips exactly; the fifth
(`asr_0`) heard "for Friday" instead of "before Friday", one error in ten words.
Each clip took 360–506 ms for 4.2–6.4 s of audio. Every clip has the same
synthetic voice, so this says nothing about accents, several speakers, phone
lines or noise.

Notes on reading the table:

- **The vision miss.** The model called the red square a "Rectangle", which is
  scored as wrong. The other five answers were exact: the error code, the
  region, the tallest and shortest bars, and the colour.
- **Absent fields.** Each of the four absent fields was returned as null and
  not invented. Each one put its invoice into review with the reason "not in
  the document: …". So `flagged_for_review = 4` per mode is the correct
  behaviour, not a failure.
- **Evidence.** "Evidence located" counts present fields whose value was found
  on a page of the source by `locate_evidence`. That check works on native
  text, or on OCR text for scans.
- **Latency.** `combined` runs both the text and vision readers and
  reconciles them, so it costs the most. It is the mode that catches
  disagreements.
- **Scale.** Six invoices is a small sample. A perfect score on clean
  synthetic invoices says little about messy real ones.
