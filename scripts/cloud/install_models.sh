#!/usr/bin/env bash
# Pull the hosted models into the compose `ollama` container, one at a time,
# and fetch the checksum-verified whisper model. About 5.9 GB of downloads.
set -euo pipefail
# Profiles required: ollama is in the "ollama" profile (without it: "no such service").
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.cloud.yml --profile app --profile ollama)
for m in qwen2.5:0.5b qwen2.5:3b qwen2.5vl:3b nomic-embed-text; do
  echo "== pulling $m"
  "${COMPOSE[@]}" exec -T ollama ollama pull "$m"
done
"${COMPOSE[@]}" exec -T ollama ollama list
scripts/fetch_whisper_model.sh
echo "Next: run capability probes on THIS host (docs/deployment/cloud.md, step 7);"
echo "probe results are bound to model digests and do not carry over from another machine."
