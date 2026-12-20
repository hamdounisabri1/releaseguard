# ReleaseGuard worker image, SCRUM-93: the backend code and virtualenv with the worker as its
# command (ADR-0004). The build context is backend/, which holds that code and its ignore file:
#   docker build -f worker/Dockerfile -t releaseguard-worker backend
# No secrets, no build args: settings arrive as environment variables at run time.

FROM ghcr.io/astral-sh/uv:0.13.9-python3.12-trixie-slim AS builder
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12.16-slim-trixie AS runtime
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin releaseguard
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --chown=root:root app ./app
COPY --chown=root:root migrations ./migrations
COPY --chown=root:root alembic.ini ./
USER 10001:10001
# No port. The worker records a heartbeat in worker_heartbeats; the Compose healthcheck is the
# process itself (restart: unless-stopped), so there is no HEALTHCHECK here.
CMD ["python", "-m", "app.worker"]
