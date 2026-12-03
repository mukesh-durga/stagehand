# Speech fixtures: provenance, licences and evaluation

Every speech clip in this repository was made on 2026-12-03 by
[`scripts/fixtures/speech_fixtures.py`](../../scripts/fixtures/speech_fixtures.py).
It replaced eight earlier clips made with macOS system voices, whose terms
for redistributing output were never confirmed. Those earlier clips are not in
this branch's history (see [asset-inventory.md](asset-inventory.md)).

## What made the audio

| Part | What | Licence | Evidence (checked 2026-12-03) |
|---|---|---|---|
| Recordings the voice learned from | LJ Speech 1.1: one reader, 13,100 clips of public-domain non-fiction | Public domain | [Dataset page](https://keithito.com/LJ-Speech-Dataset/): "License: Public Domain" |
| Voice model | `en_US-ljspeech-medium`, trained **from scratch** on LJ Speech by Bryce Beattie, so no other voice is in its chain | Public domain, as declared by its trainer; published in `rhasspy/piper-voices` (MIT) | [Trainer's page](https://brycebeattie.com/files/tts/): "LJSpeech (medium) … Trained from scratch … License: public domain". [Model card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/ljspeech/medium/MODEL_CARD). SHA-256 `6f52a751…81b87f22`, checked by the script |
| Synthesis program | Piper `piper-tts==1.8.0` and onnxruntime 1.32.0, run locally in a throwaway virtual environment | GPL-3.0-or-later (the program) | The GPL covers the program, not its output: [GPL FAQ, "WhatCaseIsOutputGPL"](https://www.gnu.org/licenses/gpl-faq.html#WhatCaseIsOutputGPL). Piper's [licensing page](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/LICENSING.md) says it makes no grant or restriction of its own over voices |
| Words spoken | Written for this project | Same as the repository | `scripts/fixtures/speech_fixtures.py` |

Piper is a fixture tool only. It is not a dependency of the API, the worker
or their images, and nothing at runtime synthesises speech.

**Remaining judgement.** Whether a trained model is a derivative of its
recordings is legally unsettled; Piper's own licensing page says so. For this
voice the question does not change the answer, since the recordings, the
model and the text are all public domain or the project's own. This is a
reading of published terms, not legal advice.

## The clips

16 kHz, mono, 16-bit WAV. Hashes and settings are in
[`speech_fixtures.json`](../../scripts/fixtures/speech_fixtures.json), and
`apps/worker/tests/test_speech_fixtures.py` fails if a tracked WAV is missing
from that manifest or no longer matches its hash.

| File | Seconds | Speed (length scale) | Used by |
|---|---|---|---|
| `apps/worker/evals/multimodal/data/asr_0.wav` … `asr_4.wav` | 4.22, 6.44, 4.32, 6.18, 5.36 | 1.00, 1.03, 0.97, 1.06, 1.00 | Speech evaluation |
| `apps/worker/worker/ai/data/probe_speech.wav` (same bytes as `asr_0`) | 4.22 | 1.00 | `python -m worker.ai.probe` (whisper.cpp check on the server) |
| `apps/worker/demos/media/call_urgent.wav` | 12.74 | 1.00 | Call-triage demo; `e2e/real-multimodal.spec.ts` |
| `apps/worker/demos/media/call_routine.wav` | 9.28 | 1.05 | Call-triage demo; `e2e/multimodal.spec.ts` (upload, preview, delete) |
| `apps/worker/tests/data/support_call.wav` | 12.42 | 1.00 | `tests/test_transcribe_node.py` |

Ground truth for the evaluation clips (exactly what is spoken):

| Clip | Text |
|---|---|
| `asr_0` | Please reset the password for my billing account before Friday. |
| `asr_1` | Our invoice export has failed twice since Monday with error code five zero two one. |
| `asr_2` | The delivery to the Rotterdam warehouse arrived two pallets short. |
| `asr_3` | I would like to cancel the annual plan and get a refund for the unused months. |
| `asr_4` | The dashboard shows checkout latency above three seconds in the European region. |

## Speech evaluation on these clips

Command, run under the shared `heavy` lock:

```bash
cd apps/worker
MODEL_PROVIDER=ollama STRONG_MODEL_NAME=qwen2.5:3b CHEAP_MODEL_NAME=qwen2.5:0.5b \
  .venv/bin/python -m evals.multimodal.run --only asr
```

Configuration: whisper.cpp 1.9.5 (Homebrew `whisper-cli`), `ggml-base.bin`
(SHA-256 `60ed5bc3dd14eea8…`), 4 threads, language auto-detected, through the
same `transcribe` node a workflow uses. Hardware: Apple M3 Pro, 18 GB, macOS,
shared with two other projects. Word error rate uses the repository's
normaliser (lower case, no punctuation, digits and number words compared
equal).

| Clip | Audio | Transcription time | WER | Language | whisper.cpp output |
|---|---|---|---|---|---|
| `asr_0` | 4.22 s | 506 ms | 0.10 | en | Please reset the password for my billing account **for** Friday. |
| `asr_1` | 6.44 s | 372 ms | 0.00 | en | Our invoice export has failed twice since Monday with error code 5021. |
| `asr_2` | 4.32 s | 360 ms | 0.00 | en | The delivery to the Rotterdam warehouse arrived two pallets short. |
| `asr_3` | 6.18 s | 411 ms | 0.00 | en | I would like to cancel the annual plan and get a refund for the unused months. |
| `asr_4` | 5.36 s | 362 ms | 0.00 | en | The dashboard shows checkout latency above 3 seconds in the European region. |

**Mean WER 0.02, maximum 0.10, 5/5 English, mean real-time factor 0.079**
(`apps/worker/evals/multimodal/results/20261203T193026Z`). The mean matches
the figure measured on the withdrawn macOS clips, but it is a new measurement
on different audio. The earlier figure is not carried over.

Other checks on the new clips:

- `tests/test_transcribe_node.py` (word error rate at most 0.25 on
  `support_call.wav`, with timestamps) passed.
- The real-model browser test (`e2e/real-multimodal.spec.ts`) uploaded
  `call_urgent.wav` and asserted a whisper.cpp transcript mentioning
  checkout: 12.7 s of audio, 3 segments, 810 ms. Its capture
  (`docs/release/screenshots/real-transcript.jpg`) also shows the router
  taking the urgent branch, which the test does not assert. The transcript
  has two small errors: "North Wind" for "Northwind" and "Check out" for
  "Checkout". See [validation](release-candidate-validation.md).

## Limits

- One synthetic voice, clean studio-like audio, no noise, no phone-line
  filtering, one accent. The figures show the pipeline works; they say
  nothing about real calls.
- Five short clips is a small sample; one wrong word moves the mean by 0.02.
- Synthesis samples noise, so re-running the script gives slightly different
  audio. The committed files and their hashes are the reference.
- On macOS the Piper 1.8.0 wheel needs `--espeak-data` pointed at a short
  path; espeak-ng rejects the long path of a nested virtual environment.
