# Multimodal evaluation: 2026-12-03T05:56:45+00:00

Host: arm64 Darwin, 18.0 GB RAM, Ollama 0.40.18. Models: qwen2.5:3b (357c53fb659c), qwen2.5vl:3b (fb90415cde1e), nomic-embed-text (0a109f422b47), whisper.cpp ggml-base.bin.

Synthetic, generated inputs with exact references (see `data/references.json`): this shows the pipeline and models working on clean inputs, not accuracy on real-world scans or recordings.

## ocr

| metric | value |
|---|---|
| items | 6 |
| mean_cer | 0.0028 |
| max_cer | 0.0169 |
| errors | 0 |
| mean_latency_ms | 100.3333 |

## asr

| metric | value |
|---|---|
| items | 5 |
| mean_wer | 0.02 |
| max_wer | 0.1 |
| language_correct | 5 |
| mean_real_time_factor | 0.1196 |
| errors | 0 |

## retrieval

| metric | value |
|---|---|
| queries | 9 |
| hit_at_1 | 1.0 |
| recall_at_3 | 1.0 |
| mrr | 1.0 |
| errors | 0 |
| mean_latency_ms | 89.5556 |

