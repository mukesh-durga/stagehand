# Stagehand worker — production image.
# Build context must be this directory (apps/worker):
#   docker build -t stagehand-worker apps/worker
#
# Multimodal tools in the image: Tesseract (OCR) and whisper.cpp (speech to
# text, built from a pinned release). The whisper model file is NOT baked in:
# mount it read-only and set WHISPER_MODEL_PATH (scripts/fetch_whisper_model.sh
# downloads and verifies it; docker-compose.yml mounts ./var/models).

# ---- whisper.cpp: a static whisper-cli, built from a pinned tag ----
FROM debian:bookworm-slim AS whisper
ARG WHISPER_CPP_VERSION=v1.9.5
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${WHISPER_CPP_VERSION}" https://github.com/ggml-org/whisper.cpp /src \
    && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF \
         -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF \
    && cmake --build /build --target whisper-cli -j "$(nproc)" \
    && install -m 0755 /build/bin/whisper-cli /usr/local/bin/whisper-cli

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# OCR engine (English data). libgomp1: OpenMP runtime used by whisper-cli.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=whisper /usr/local/bin/whisper-cli /usr/local/bin/whisper-cli

WORKDIR /app

# Install Python dependencies first (better layer caching).
COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install .

# Worker code.
COPY worker ./worker

# Run as a non-root user.
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app \
    && mkdir -p /data/artifacts && chown appuser:appuser /data/artifacts
# Same uid in the API and worker images: they share the artifacts volume.
USER appuser

# The worker is a long-running background process; it has no HTTP port.
# Migrations are applied by the API release step, not by the worker.
CMD ["python", "-m", "worker.main"]
