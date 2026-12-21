# syntax=docker/dockerfile:1
#
# JARVIS ONE container image.
#
#   docker build -t jarvis-one:core .
#   docker build -t jarvis-one:voice --build-arg JARVIS_EXTRAS=requirements/voice.txt .
#   docker build -t jarvis-one:vision --build-arg JARVIS_EXTRAS=requirements/vision.txt .
#
# The optional extras are installed on top of the core set. Feature plugins
# stay disabled until they are enabled in configs/plugins.yaml, so an extra
# dependency never changes runtime behaviour by itself.

FROM python:3.15-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    JARVIS_HOME=/app \
    JARVIS__GATEWAY__HOST=0.0.0.0 \
    JARVIS__GATEWAY__PORT=8000

ARG JARVIS_EXTRAS=""
ARG DEBIAN_FRONTEND=noninteractive
# CPU-only torch build index. The core set pulls torch transitively through
# sentence-transformers; the default Linux wheel drags in a multi-gigabyte
# CUDA stack that these containers never use.
ARG TORCH_CPU_INDEX=https://download.pytorch.org/whl/cpu

WORKDIR /app

# curl is used by the health check; libgl/ffmpeg support vision and audio.
# libportaudio2/espeak-ng support the voice profile (sounddevice, Kokoro TTS).
# build-essential + linux-libc-dev are needed to compile evdev (pynput's Linux
# backend) and are purged again after the Python install.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        ffmpeg \
        libgl1 \
        libglib2.0-0 \
        libportaudio2 \
        espeak-ng \
        build-essential \
        linux-libc-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements ./requirements
COPY pyproject.toml README.md ./
COPY src ./src

# CPU torch is installed first so the resolver sees it as satisfied; a cache
# mount keeps pip downloads across retries (BuildKit docker driver). Voice and
# vision extras need the matching torchaudio/torchvision builds from the same
# CPU index, otherwise pip would pull CUDA-linked wheels from PyPI.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --upgrade pip \
    && if [ -z "$JARVIS_EXTRAS" ]; then \
         python -m pip install --index-url "$TORCH_CPU_INDEX" torch; \
       else \
         packages="torch"; \
         case "$JARVIS_EXTRAS" in *voice*) packages="$packages torchaudio" ;; esac; \
         case "$JARVIS_EXTRAS" in *vision*) packages="$packages torchvision" ;; esac; \
         python -m pip install --index-url "$TORCH_CPU_INDEX" $packages; \
       fi \
    && python -m pip install -r requirements/core.txt \
    && if [ -n "$JARVIS_EXTRAS" ]; then python -m pip install -r "$JARVIS_EXTRAS"; fi \
    && if [ -n "$JARVIS_EXTRAS" ]; then \
         case "$JARVIS_EXTRAS" in *voice*) \
           python -m pip install --no-deps openwakeword ;; \
         esac; \
       fi \
    && python -m pip install --no-deps . \
    && apt-get purge -y --auto-remove build-essential linux-libc-dev \
    && rm -rf /var/lib/apt/lists/*

COPY configs ./configs

RUN useradd --create-home --shell /usr/sbin/nologin jarvis \
    && mkdir -p /app/data /app/models /app/artifacts /app/backups \
    && chown -R jarvis:jarvis /app

USER jarvis

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["jarvis", "up", "--host", "0.0.0.0", "--port", "8000"]
