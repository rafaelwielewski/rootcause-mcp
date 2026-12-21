# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ARG EXTRAS="gcp aws remote"
WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src

RUN EXTRA_FLAGS=""; \
    for extra in $EXTRAS; do EXTRA_FLAGS="$EXTRA_FLAGS --extra $extra"; done; \
    uv sync --frozen --no-dev $EXTRA_FLAGS

FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --system rootcause && useradd --system --gid rootcause --create-home rootcause

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    ROOTCAUSE_CONFIG=/etc/rootcause/config.yaml \
    ROOTCAUSE_LOG_LEVEL=INFO

USER rootcause
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/healthz', timeout=3)"

CMD ["sh", "-c", "exec rootcause-mcp serve --transport streamable-http --host 0.0.0.0 --port ${PORT:-8000} --path /mcp --stateless --config ${ROOTCAUSE_CONFIG}"]
