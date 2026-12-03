# Multimodal evaluation: 2026-12-03T19:30:26+00:00

Host: arm64 Darwin, 18.0 GB RAM, Ollama 0.40.18. Models: qwen2.5:3b (357c53fb659c), qwen2.5vl:3b (fb90415cde1e), nomic-embed-text (0a109f422b47), whisper.cpp ggml-base.bin.

Synthetic, generated inputs with exact references (see `data/references.json`): this shows the pipeline and models working on clean inputs, not accuracy on real-world scans or recordings.

## asr

| metric | value |
|---|---|
| items | 5 |
| mean_wer | 0.02 |
| max_wer | 0.1 |
| language_correct | 5 |
| mean_real_time_factor | 0.079 |
| errors | 0 |

