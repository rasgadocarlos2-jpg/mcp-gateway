# syntax=docker/dockerfile:1.7

# --- build stage ---------------------------------------------------------
FROM python:3.12-slim-bookworm AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip build && \
    python -m build --wheel --outdir /dist

# --- runtime stage -------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

# Non-root user for the process.
RUN groupadd --system --gid 10001 mcpg && \
    useradd --system --uid 10001 --gid mcpg --home /home/mcpg --create-home mcpg && \
    mkdir -p /app /data && chown -R mcpg:mcpg /app /data

WORKDIR /app
COPY --from=build /dist/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm -f /tmp/*.whl

ENV MCP_GATEWAY_DB=/data/mcp-gateway.db \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER mcpg
EXPOSE 8808

# Operators MUST supply MCP_GATEWAY_TOKEN and a config at /app/config.yml.
CMD ["mcp-gateway", "run", "/app/config.yml", "-t", "http", "--host", "0.0.0.0", "--public"]
