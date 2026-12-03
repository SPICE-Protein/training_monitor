# syntax=docker/dockerfile:1

# The dashboard is static; Bun is only needed for this stage. The runtime
# image never runs Node or Bun.
FROM oven/bun:1 AS frontend
USER root
WORKDIR /src
COPY frontend/package.json frontend/bun.lock ./
RUN bun install --frozen-lockfile
COPY frontend/ ./
RUN bun run build

FROM python:3.12-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="SPICE Training Monitor" \
      org.opencontainers.image.description="Self-hosted experiment tracking, dashboard and refill executor for long training lineages" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

# tini reaps children and forwards signals. gosu lets the entrypoint fix a
# freshly mounted data disk as root and then drop to 10001. sqlite3 is for
# operator backups and checks from inside the container. git backs the project
# workspace sync, and openssh-client supplies both clone authentication and
# the ssh-keygen the monitor uses for its Slurm identity. ca-certificates is
# needed for HTTPS clones and imports.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git gosu \
       openssh-client sqlite3 tini \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/root/.cache/uv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    HOME=/home/spice \
    SPICE_MONITOR_DB=/data/monitor.db \
    SPICE_MONITOR_FRONTEND=/app/frontend/build

RUN groupadd --gid 10001 spice \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/spice \
       --shell /usr/sbin/nologin spice \
    && mkdir -p /app/frontend /data \
    && chown 10001:10001 /data

WORKDIR /app

# Resolve the locked dependency set before copying the source, so a code change
# does not reinstall fastapi/sqlalchemy. `--extra lua` matches install.sh: the
# flow sandbox is optional, but the shipped image should not lose a feature.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra lua

COPY spice_monitor ./spice_monitor
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --extra lua

# Fail the build, not the first request, if a runtime import or the console
# script is missing.
RUN python -c "import aiosqlite, fastapi, lupa, sqlalchemy" \
    && spice-monitor --help >/dev/null \
    && command -v git >/dev/null && command -v ssh-keygen >/dev/null

COPY --from=frontend /src/build ./frontend/build
RUN test -f /app/frontend/build/index.html
COPY deploy/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh

EXPOSE 8080
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3)"

# The entrypoint starts as root only to fix ownership of a fresh persistent
# disk, then execs the server as 10001. `docker run --user 10001` skips that.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["spice-monitor", "serve", "--host", "0.0.0.0", "--port", "8080"]
