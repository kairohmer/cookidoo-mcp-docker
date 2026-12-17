FROM python:3.13-slim

LABEL org.opencontainers.image.source="https://github.com/kairohmer/cookidoo-mcp-docker" \
      org.opencontainers.image.description="MCP server that uploads recipes from LLM sessions to Cookidoo (Thermomix)" \
      org.opencontainers.image.licenses="MIT"

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first so they cache independently of source changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --create-home app
USER app

# Inside the container the server must be reachable from outside.
# "::" binds dual-stack: with Docker's ip6tables enabled, published ports
# are DNATed to the container's IPv6 address, so an IPv4-only bind would
# silently black-hole all IPv6 traffic.
ENV MCP_HOST=:: \
    MCP_PORT=8000

EXPOSE 8000

CMD ["uv", "run", "--no-sync", "cookidoo-mcp"]
