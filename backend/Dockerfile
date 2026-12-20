# ReleaseGuard backend (API) image, SCRUM-93. The worker image (worker/Dockerfile) is the same
# build with another command. Build context is backend/:
#   docker build -t releaseguard-backend backend
# No secrets, no build args: every setting arrives as an environment variable at run time.

# --- builder: the locked, production-only virtualenv ---------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.9-python3.12-trixie-slim AS builder
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-editable

# --- runtime ---------------------------------------------------------------------------------
FROM python:3.12.16-slim-trixie AS runtime
# Debian security updates, so a fixed OS package never fails the Trivy gate; apt lists dropped.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin releaseguard
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# app/ holds the setup templates (app/templates) and migrations/ + alembic.ini serve
# `alembic upgrade head`; the status page reads migrations/ next to app/.
COPY --chown=root:root app ./app
COPY --chown=root:root migrations ./migrations
COPY --chown=root:root alembic.ini ./
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
