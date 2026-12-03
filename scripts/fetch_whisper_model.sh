#!/usr/bin/env bash
# Download the whisper.cpp "base" model (148 MB) used for speech to text, and
# verify its checksum. Free; no account needed. Idempotent.
#
#   scripts/fetch_whisper_model.sh            # -> var/models/whisper/ggml-base.bin
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/var/models/whisper/ggml-base.bin"
URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin"
SHA256="60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"

sum() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

mkdir -p "$(dirname "$DEST")"
if [[ -f "$DEST" && "$(sum "$DEST")" == "$SHA256" ]]; then
  echo "ok: $DEST (checksum verified)"
  exit 0
fi
echo "downloading $URL"
curl -fL --retry 3 -o "$DEST.part" "$URL"
got="$(sum "$DEST.part")"
if [[ "$got" != "$SHA256" ]]; then
  rm -f "$DEST.part"
  echo "checksum mismatch: got $got, expected $SHA256" >&2
  exit 1
fi
mv "$DEST.part" "$DEST"
echo "ok: $DEST"
