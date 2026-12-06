# Build from the public monorepo root:
#   docker build -f services/api/Dockerfile .
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=ghcr.io/astral-sh/uv:latest@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/tmp/uv-cache \
    SIX_DATA_DIR=/data

# ffmpeg/ffprobe support interview media. Writer compiles and SyncTeX lookups run
# in the LaTeX service (services/latex), so this image carries no TeX toolchain.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && command -v ffmpeg >/dev/null \
    && command -v ffprobe >/dev/null \
    && find /var/lib/apt/lists -mindepth 1 -delete

RUN useradd --create-home --uid 10001 sixsentences \
    && mkdir -p /data /privacy /workspace/services/api \
    && chown sixsentences:sixsentences /data /privacy

# Install the local public engine and the server from one hash-bound uv lock.
# The build fails if the root engine is not exactly 0.2.0a4.
WORKDIR /workspace
COPY pyproject.toml README.md LICENSE NOTICE THIRD_PARTY_NOTICES.md /workspace/
COPY src /workspace/src
COPY services/api/pyproject.toml services/api/README.md services/api/uv.lock /workspace/services/api/
RUN uv sync --project /workspace/services/api --frozen --no-dev --no-install-project --no-editable

COPY services/api/src /workspace/services/api/src
COPY services/api/alembic.ini /workspace/services/api/alembic.ini
COPY services/api/alembic /workspace/services/api/alembic
RUN uv sync --project /workspace/services/api --frozen --no-dev --no-editable \
    && uv cache clean

ENV PATH="/workspace/services/api/.venv/bin:${PATH}"
WORKDIR /workspace/services/api
USER sixsentences
EXPOSE 8000

# SIX_SERVICE picks the deployable (identity, library, research, ...); "all" serves every route.
CMD ["uvicorn", "--factory", "sixsentences_server.api.asgi:create", "--host", "0.0.0.0", "--port", "8000", "--ws", "websockets-sansio", "--ws-max-size", "16384", "--ws-max-queue", "8", "--ws-per-message-deflate", "false"]
