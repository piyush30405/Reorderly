# syntax=docker/dockerfile:1
# Reorderly backend image. Python 3.12 is pinned for ML dependency compatibility
# (docs/adr/0002). Dependencies are managed by uv from uv.lock.

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim-bookworm AS base
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home-dir /app app


# Development image: includes the dev dependency group (pytest, ruff). Source code is
# bind-mounted by docker-compose, so only dependencies are baked in.
FROM base AS dev
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-install-project
COPY --chown=app:app . .
USER app
EXPOSE 8000
# --no-proxy-headers: the client IP is always the direct peer (docs/adr/0006).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--reload"]


# Runtime image: production dependencies only, code copied in.
FROM base AS runtime
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-install-project --no-dev
COPY --chown=app:app . .
USER app
EXPOSE 8000
# --no-proxy-headers until Phase 9 puts a trusted reverse proxy in front (docs/adr/0006).
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-proxy-headers"]
