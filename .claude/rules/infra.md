---
paths:
  - "infra/**"
  - "**/Dockerfile"
  - "**/Dockerfile.*"
  - "**/docker-compose*.yml"
  - "**/compose*.yml"
---

# Infrastructure rules (Docker, Compose, VPS)

## Images
- Multi-stage Dockerfiles for backend, worker and frontend (`output: "standalone"`). Run as a **non-root** user. Use a slim base pinned to a version.
- The backend runs `uvicorn … --no-proxy-headers`; production sets `TRUSTED_PROXIES` to Caddy's address or network (login throttling keys on the client IP, see `security.md`).
- No secrets in images or build args. Configuration comes from environment variables at runtime.
- Every image must pass Trivy with no HIGH/CRITICAL findings before it's pushed.
- **Built (SCRUM-93):** `backend/Dockerfile` (uvicorn on 8000, `--no-proxy-headers`, healthcheck on `/healthz`), `worker/Dockerfile` (context `backend/`: `docker build -f worker/Dockerfile backend`; `python -m app.worker`, no port) and `frontend/Dockerfile` (Next `standalone`, port 3000). Python images build the `uv` environment (`uv sync --frozen --no-dev --no-editable`) in a builder stage and copy `/opt/venv` into `python:3.12.16-slim-trixie`; the frontend runtime has no npm, corepack or yarn. Runtime stages run `apt-get upgrade` (Debian security fixes), so only unfixable findings remain, which `--ignore-unfixed` skips. Users: uid 10001 (backend, worker), `node` (frontend). `.dockerignore` keeps `.env*`, keys and tests out, and `NEXT_PUBLIC_API_BASE_URL` stays unset at build (the browser uses `/api/v1`). The `images` job of `ci.yml` builds, checks `id -u` is not 0, and scans with Trivy (pinned binary, hard-coded `TRIVY_SHA256`; not a required check). `.trivyignore.yaml` holds one narrow false positive (the `gcp-service-account` secret rule matching `anthropic` SDK docstrings); fix a real finding by upgrading the base image or package, never by ignoring it.

## Compose
- `infra/docker-compose.yml` for local development (db, backend, frontend, worker).
- Production Compose (`infra/docker-compose.prod.yml`, SCRUM-94; run with `docker compose --env-file .env -f …`): `proxy` (Caddy, automatic TLS, no `env_file`, fixed address `172.30.0.10` = the backend's `TRUSTED_PROXIES`) · `frontend` · `backend` · `worker` · `migrate` (one-shot `alembic upgrade head`, never the seed) · `db` (named volume, no `ports`, only on the `internal: true` network).
- Caddy serves **one origin**: `/` → frontend, `/api/*` → backend (including `/api/v1/github/webhooks` and `/api/v1/releases/ci`). No CORS in production (ADR-0007).
- The worker needs outbound access to GitHub, the LLM provider and the TaskFlow health URLs. It needs no published port.
- Postgres uses a **named volume** and is **never exposed publicly** (internal network only).
- Pin production images by digest in `.env` (`BACKEND_IMAGE=ghcr.io/…@sha256:…`), so rolling back ReleaseGuard itself means changing the digest and running `pull`, then `up -d --wait --no-build` (never `--build` with pinned images: it would build the checkout instead). In `docker-compose.prod.yml` the proxy and the backend share only the `edge` network (a second shared network lets Caddy connect from an address `TRUSTED_PROXIES` doesn't trust), and `db` gets only `POSTGRES_USER`/`POSTGRES_PASSWORD`, never the env file.
- Give services healthchecks. The backend depends on db being healthy.

## VPS deploy
- Deploy sequence: `docker compose pull` → `docker compose up -d --wait --no-build` (the `migrate` service runs `alembic upgrade head` first; the backend and worker wait for it) → `curl -fsS https://<host>/healthz` (the backend serves `/healthz` and `/readyz` at its root, not under `/api/v1`; Caddy routes `/healthz` to it). Always with `--env-file <env file> -f infra/docker-compose.prod.yml`.
- The env file on the VPS is readable only by the deploy user (`chmod 600`).
- TaskFlow environments run as separate Compose projects (`taskflow-dev`, `taskflow-staging`, `taskflow-prod`) if they share the VPS.
- **TaskFlow deploy target** (taskflow repo `deploy/`, SCRUM-39): ports 8081/8082/8083 on the VPS, health URLs `http://<VPS_IP>:808x/health`. Each environment has **its own deploy key**, pinned in `authorized_keys` as `restrict,command="/opt/taskflow/bin/taskflow-deploy <environment>"`, so a key can only deploy a digest to its own environment. One shared key would let any workflow that can read the development secrets deploy production. The script, the compose file and `authorized_keys` are owned by root and installed by `deploy/install.sh`. The script never runs `compose up --wait` on health: an unhealthy release must deploy and be caught by ReleaseGuard's verification as `unhealthy`, not fail the run.

## Backups
- `infra/scripts/backup.sh`: nightly `pg_dump` (compressed), keeping 7 daily and 4 weekly copies, plus an **off-host** copy.
- `infra/scripts/restore.sh`: restore into a scratch container, then `alembic current` and a row-count check.
- **Built (SCRUM-97):** `backup.sh [--env-file] [--compose-file] [--dest] [--local-only]` runs `pg_dump -Fc` inside the `db` container (so no password leaves it), writes mode-600 dumps, prunes to 7 daily and 4 weekly, copies off-host with `rsync`/`scp` to `BACKUP_OFFHOST_DEST` (unset and no `--local-only` is a failure), and logs every failure to stderr and `<dest>/backup.log`. `restore.sh <dump>` uses a scratch `postgres:17-alpine` with a random password (mode-600 temp env files, never on a command line) on an `--internal` network, removed with its volume (`rm -f -v`), then the backend image's `alembic current` and row counts. Tests: `infra/tests/test_backup_restore_sh.py` (fake `docker`/`rsync`). Procedure and test date: `infra/README.md` § Backups.
- A backup only counts once a restore has been tested. Do one restore test before v1.0.0.

## Lessons learned
- **After changing `.env`, recreate the compose services (`up -d --force-recreate`), never just `restart`; a host-path setting a container reads needs a mount plus an in-container path.** Why: `env_file` is read only at container creation, so Connect stayed refused with stale empty OAuth settings, and the worker got the Windows key path with no mount, so installation checks would have stayed `pending`. (2026-12-04, SCRUM-138)
