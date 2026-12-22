# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.9.26@sha256:9a23023be68b2ed09750ae636228e903a54a05ea56ed03a934d00fe9fbeded4b AS uv
FROM python:3.12.14-slim-trixie@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src

# Install exactly what uv.lock pins, so rebuilding a tag cannot pull different dependencies
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    uv sync --locked --no-dev --no-editable --extra mcp --compile-bytecode \
    && rm -rf /app/src \
    && mkdir -p /state \
    && chown 1000:1000 /state

ARG VERSION=0.0.0
ARG VCS_REF=unknown
ARG BUILD_DATE=unknown
LABEL org.opencontainers.image.title="centralbank-data" \
      org.opencontainers.image.description="Read-only MCP server for European and UK central bank statistical warehouses" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/benjamin-di/centralbank-data" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.created="${BUILD_DATE}"

ENV PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH
# Fewer allocator pools: threads otherwise each keep the memory of a large answer.
ENV MALLOC_ARENA_MAX=2
USER 1000:1000
EXPOSE 8080
ENTRYPOINT ["centralbank-data-mcp"]
CMD ["--transport", "http", "--host", "0.0.0.0", "--port", "8080", "--cache-dir", "/state"]
