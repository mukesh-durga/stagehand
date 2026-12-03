# Self-hosting Stagehand

You can run all of Stagehand on your own machine or server with Docker
Compose. Self-hosted, **you** choose the limits; nothing calls a paid service
unless you add your own provider key.

The 429 "quota exhausted" response links to this page, as does the Models and
providers page.

## What runs where

| Service | Image | Notes |
|---|---|---|
| `postgres`, `redis`, `clickhouse` | official images | Bound to 127.0.0.1. ClickHouse is optional; see the free-tier profile. |
| `api` | `apps/api/Dockerfile` | Port 127.0.0.1:8000. Applies migrations on start. Holds the **public** credential key only: compose blanks `CREDENTIAL_PRIVATE_KEY` for it even if `.env` sets it. |
| `worker` | `apps/worker/Dockerfile` | Includes Tesseract (OCR) and whisper.cpp v1.9.5 (speech), built from source. Reads the whisper model from `./var/models` (read-only mount). |
| `ollama` | `ollama/ollama:0.40.18` | Optional (profile `ollama`). **No published port**: it is reachable only from the compose network. You can run Ollama on the host instead. |

`api` and `worker` share the `artifacts` volume (`/data/artifacts`), where
uploads live. Both images run as uid 10001.

## Steps

```bash
git clone <your fork> stagehand && cd stagehand
cp .env.example .env              # fill in the secrets; never commit .env
apps/api/.venv/bin/python scripts/credential_keys.py   # optional: keys for personal provider credentials
scripts/fetch_whisper_model.sh    # 148 MB, checksum-verified; needed for speech to text

# Models: either Ollama on the host (default OLLAMA_BASE_URL_CONTAINER=http://host.docker.internal:11434) ...
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:3b && ollama pull qwen2.5vl:3b && ollama pull nomic-embed-text
docker compose --profile app up -d --build

# ... or Ollama in compose (internal only):
#   set OLLAMA_BASE_URL_CONTAINER=http://ollama:11434 in .env, then
docker compose --profile app --profile ollama up -d --build
docker compose exec ollama ollama pull qwen2.5:3b   # and the others above
```

Then serve the web app. Either run `npm run build` in `apps/web` with
`VITE_API_BASE_URL` set to your API's public URL and host `dist/` anywhere
static, or use Vercel; see `docs/deployment.md`.

## Before exposing it to the internet

- Put a TLS reverse proxy (for example Caddy, which gets certificates
  automatically) in front of `127.0.0.1:8000`. Proxy WebSockets on
  `/ws/runs/*` too.
- **Never publish Ollama's port.** It has no authentication. The compose file
  does not publish it; keep it that way.
- Set `APP_ENV=production`, a long `JWT_SECRET_KEY`, `BACKEND_CORS_ORIGINS`
  and `FRONTEND_URL`.
- Keep `BYOK_ALLOW_LOOPBACK_ENDPOINTS=false` on a multi-user server. It lets
  users point a "provider" at services on the server itself.
- Choose quotas for your hardware. `.env.freetier.example` is a conservative
  starting point.

## Verified

Checked on 2026-12-03 (Docker 29.5, Colima, arm64):

- `docker build` succeeds for both images. The worker image compiles
  whisper.cpp v1.9.5 from source in a builder stage.
- In the worker container (uid 10001, `/data/artifacts` owned by
  `appuser`), run against the committed evaluation samples:
  - Tesseract 5.5.0: OCR of `ocr_0.png` gave "Shipping manifest 7781 /
    Pallets: 12 Weight: 940 kg", at 96.6 mean confidence.
  - whisper.cpp with the mounted `ggml-base.bin`: `asr_0.wav` transcribed
    exactly ("Please reset the password for my billing account before
    Friday."), with language `en`. That was the earlier macOS-voice clip,
    since replaced by a redistributable one
    ([speech-fixtures.md](../release/speech-fixtures.md)); the container
    check has not been repeated with the new clip.
  - pypdfium2 loads.
- `docker compose config` validates the default and the free-tier
  profiles. The free-tier profile starts postgres, redis, api, ollama and
  worker; ClickHouse is not started.

Not run: the full multi-container stack executing the multimodal workflows
in containers. The existing `scripts/container_smoke_check.sh` covers text
workflows in containers, and the multimodal workflows were verified on the
host stack (`docs/workflows/multimodal.md`).
