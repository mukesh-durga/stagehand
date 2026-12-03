# Multimodal evaluation: 2026-12-03T06:00:24+00:00

Host: arm64 Darwin, 18.0 GB RAM, Ollama 0.40.18. Models: qwen2.5:3b (357c53fb659c), qwen2.5vl:3b (fb90415cde1e), nomic-embed-text (0a109f422b47), whisper.cpp ggml-base.bin.

Synthetic, generated inputs with exact references (see `data/references.json`): this shows the pipeline and models working on clean inputs, not accuracy on real-world scans or recordings.

## invoices

| mode | items | field_accuracy | field_accuracy_native | field_accuracy_scanned | fabricated_fields | absent_fields | evidence_located | flagged_for_review | errors | mean_latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| auto | 6 | 1.0 | 1.0 | 1.0 | 0 | 4 | 20/20 | 4 | 0 | 8009.3333 |
| combined | 6 | 1.0 | 1.0 | 1.0 | 0 | 4 | 20/20 | 4 | 0 | 27215.8333 |
| vision | 6 | 1.0 | 1.0 | 1.0 | 0 | 4 | 20/20 | 4 | 0 | 12182.0 |

## vision_qa

| metric | value |
|---|---|
| items | 6 |
| exact_match | 0.8333 |
| answer_contained | 0.8333 |
| errors | 0 |
| mean_latency_ms | 15685.6667 |
| mean_input_tokens | 1081.1667 |

