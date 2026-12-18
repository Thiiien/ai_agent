# syntax=docker/dockerfile:1

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml AI_AGENT_PLAN.md ./
COPY app ./app
COPY bridges ./bridges
COPY voice_station ./voice_station
COPY ui ./ui
COPY prompts ./prompts

RUN pip install --no-cache-dir . && mkdir -p /app/data/voice_models/piper /app/data/voice_models/whisper /app/data/voice_models/sherpa

EXPOSE 8001 9120
CMD ["python", "-m", "app.main"]

FROM runtime AS voice-station

RUN apt-get update && apt-get install -y --no-install-recommends \
        libportaudio2 \
        libsndfile1 \
        alsa-utils \
        pulseaudio-utils \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir ".[voice]"

CMD ["python", "-m", "voice_station"]
