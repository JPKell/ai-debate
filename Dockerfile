# syntax=docker/dockerfile:1.12
# Suite app image (docs/docker.md). Digests are bumped in the monthly upkeep.

# ---- 1. Frontend build (Node is build-only) ----
FROM node:24-trixie-slim@sha256:dba4ec110a0d6a2f5c030319586a231e634325e344b80577e25f9cbf303aa6f7 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN --mount=type=secret,id=npm_token,env=NODE_AUTH_TOKEN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2. Python dependencies ----
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS deps
COPY --from=ghcr.io/astral-sh/uv:0.13.0@sha256:cdc6093146eb3ff6a40107b38f008b789e050e77ad87865e381d9917da55a168 /uv /bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock ./
# Shared suite packages come from git tags. The token (needed only if the repo is private) is a
# build secret, so it never lands in a layer.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN \
    if [ -n "$GITHUB_TOKEN" ]; then git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/"; fi; \
    uv sync --frozen --no-dev --no-install-project; rm -f /root/.gitconfig
COPY app/ app/
RUN uv sync --frozen --no-dev --no-editable

# ---- 3. Runtime: no compilers, git, curl or package managers ----
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG APP_VERSION=0.0.0
LABEL org.opencontainers.image.source="https://github.com/JPKell/ai-debate" \
      org.opencontainers.image.version="${APP_VERSION}" \
      suite.standards="0.1.17"
# postgresql-client-18 is for `app backup` and `app restore` only. `upgrade` takes Debian's security
# fixes released after the pinned base image (DOCKER-001 pins it; trivy fails on fixable HIGHs).
# pip is removed: the app runs from /opt/venv and never installs at run time, and pip's bundled
# copies of urllib3 and msgpack would otherwise be scanned as the image's own.
# The client must match the server's major version (Postgres 18; Debian ships 17, and pg_dump
# refuses a newer server), so it comes from apt.postgresql.org.
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates postgresql-common \
    && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
    && apt-get install -y --no-install-recommends postgresql-client-18 \
    && apt-get purge -y --auto-remove postgresql-common ssl-cert \
    && rm -rf /var/lib/apt/lists/* /etc/ssl/private/ssl-cert-snakeoil.key /etc/ssl/certs/ssl-cert-snakeoil.pem \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip /usr/local/lib/python3.13/site-packages/pip-*.dist-info \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.13 \
    && groupadd -g 10001 app && useradd -u 10001 -g app -M -s /usr/sbin/nologin app
COPY --from=deps /opt/venv /opt/venv
COPY alembic.ini /srv/alembic.ini
# /health/ready reports the standards version from this file (HEALTH-005).
COPY standards.lock /srv/standards.lock
COPY prompts /srv/prompts
COPY --from=web /web/dist /srv/web/dist
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION} AI_DEBATE_WEB_DIR=/srv/web/dist DATA_DIR=/data PORT=8080
WORKDIR /srv
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2).status == 200 else 1)"]
# --forwarded-allow-ips: the compose network gateway only (nginx reaches the app through it).
CMD ["sh", "-c", "exec uvicorn app.suite.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips ${FORWARDED_ALLOW_IPS:?set FORWARDED_ALLOW_IPS to the network gateway} --no-server-header"]
