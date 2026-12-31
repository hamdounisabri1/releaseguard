# infra/

Docker Compose, the reverse proxy and operations scripts for running ReleaseGuard itself, plus the GitHub repository settings.

| Path | Contents | Ticket |
|---|---|---|
| [`github/`](github/) | Repo settings as code: `protect-main` ruleset, rebase-merge only, labels | SCRUM-7 (Sprint 0) |
| [`docker-compose.yml`](docker-compose.yml) | Local development stack: db (Postgres 17), backend, worker, frontend | SCRUM-32 (Sprint 1), worker SCRUM-41 |
| Production images: [`backend/Dockerfile`](../backend/Dockerfile), [`worker/Dockerfile`](../worker/Dockerfile) (context `backend/`), [`frontend/Dockerfile`](../frontend/Dockerfile) | Multi-stage, pinned slim bases, non-root; scanned by Trivy in the `images` job of `ci.yml` (`.trivyignore.yaml` lists one false positive) | SCRUM-93 (Sprint 6) |
| [`postgres/init/`](postgres/init/) | First-start SQL for the local db: creates `releaseguard_test` | SCRUM-32 (Sprint 1) |
| [`docker-compose.prod.yml`](docker-compose.prod.yml) | Production stack: proxy (Caddy), frontend, backend, worker, migrate, db ([below](#production-stack)) | SCRUM-94 (Sprint 6) |
| [`docker-compose.e2e.yml`](docker-compose.e2e.yml), [`e2e/`](e2e/) | Overlay on the dev stack for the Playwright tests (project `releaseguard-e2e`), a fake GitHub and `run.sh` (`bash infra/e2e/run.sh`) | SCRUM-103 (Sprint 6) |
| [`reverse-proxy/`](reverse-proxy/README.md) | Caddy: one origin, `/` → frontend, `/api` → backend, automatic TLS | SCRUM-94 (Sprint 6) |
| [`scripts/`](scripts/README.md) | Backup, restore and deploy scripts | SCRUM-97 (Sprint 6) |

## Local development stack

`docker compose -f infra/docker-compose.yml up -d db` starts Postgres only (run the apps on the host); `up -d --wait` starts db, backend and frontend with hot reload. Settings come from the repo-root `.env` (`env_file`); it must set `POSTGRES_PASSWORD` (see `.env.example`).

- **No secrets in the file.** The backend container builds `DATABASE_URL` at start for host `db` without a password and passes `POSTGRES_PASSWORD` as libpq's `PGPASSWORD`, because Compose's own `${...}` interpolation reads `infra/.env` or the shell, never the repo-root `.env`.
- **Localhost only.** Every published port binds to `127.0.0.1` (`DB_PORT`, `BACKEND_PORT`, `FRONTEND_PORT` change the host side; set them in the shell or `infra/.env`).
- **Volumes:** `db-data` (Postgres), `backend-venv` and `uv-cache` (Linux venv, kept apart from a host `.venv`), `frontend-node-modules`, `frontend-next` and `pnpm-store` (kept out of the bind-mounted `frontend/`). `down -v` resets them all, including the database.
- The backend runs `alembic upgrade head` and the idempotent seed on every start. `DATABASE_URL` exists only in its start command's shell, so restart the service (`docker compose -f infra/docker-compose.yml restart backend`) rather than running those through `exec`.
- **After editing `.env`, recreate, don't restart:** `docker compose -f infra/docker-compose.yml up -d --force-recreate backend worker`. `env_file` is read when a container is created; `restart` keeps the old environment (SCRUM-138).
- **GitHub App key (worker):** `GITHUB_APP_PRIVATE_KEY_PATH` in `.env` is a host path. The worker mounts its folder read-only at `/run/releaseguard` (`GITHUB_APP_KEY_DIR`, default `~/.releaseguard`; set it in the shell or `infra/.env`) and reads the same file name there. The backend needs no key (the API never calls GitHub). **On Linux, create the folder before the first `up`** (`mkdir -p ~/.releaseguard`): otherwise Docker creates it owned by root, and the key can't be moved in (`sudo chown "$USER" ~/.releaseguard` fixes it).

## One-command install

`./setup.sh [--domain <host>]` (repo root) checks Docker, the Compose plugin and that ports 80 and 443 are free (naming what holds them, before anything is written), asks only for the domain (default `localhost`), writes `.env` from `.env.example` with fresh random secrets (database password, `SECRETS_ENCRYPTION_KEY`, webhook secret; mode 600), starts the production stack below and prints `https://<domain>/setup` plus the command that shows the first-run setup token.

- It refuses to overwrite an existing `.env`, and writes nothing when Docker or Compose is missing or the domain isn't a plain host name.
- Back up `SECRETS_ENCRYPTION_KEY` with the `.env`: stored GitHub App credentials can't be read without it.
- `--no-start` writes `.env` only. Tests: `uv run --no-project --with pytest pytest infra/tests`.

The VPS bootstrap, step by step: [docs/DEPLOY.md](../docs/DEPLOY.md).

## Production stack

[`docker-compose.prod.yml`](docker-compose.prod.yml) (project `releaseguard-prod`, so it never shares volumes with the dev stack): `proxy` (Caddy, automatic TLS, ports 80/443) → `frontend` and `backend`, plus `worker`, the one-shot `migrate` (`alembic upgrade head`; never the seed) and `db`.

```bash
# .env: chmod 600; ENV=production, SITE_DOMAIN, SITE_ORIGIN=https://<SITE_DOMAIN>, DATABASE_URL (host db), secrets
docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait
curl -fsS https://<SITE_DOMAIN>/healthz
# images pinned by digest (BACKEND_IMAGE etc. = ghcr.io/...@sha256:...): never build
docker compose --env-file .env -f infra/docker-compose.prod.yml pull
docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --wait --no-build
```

- **Pass `--env-file` as well as having the file:** Compose's interpolation (`SITE_DOMAIN`, the image variables) doesn't read the repo-root `.env`; the containers read the same file through `env_file` (`RELEASEGUARD_ENV_FILE`, default `../.env`, required: a missing file stops `up`). Keep it `chmod 600`.
- **One origin:** Caddy sends `/api/*` and `/healthz` to the backend and the rest to the frontend; no CORS. The proxy has no `env_file`, so no secret reaches it.
- **`TRUSTED_PROXIES`:** the compose file sets it to `172.30.0.10`, Caddy's fixed address on the `edge` network (subnet `172.30.0.0/24`, dynamic addresses from `172.30.0.128/25` only), so only Caddy can set `X-Forwarded-For`. Proxy and backend share only `edge`: a second shared network would let Caddy connect from an untrusted address. Don't reuse that subnet elsewhere on the host.
- **The database is never exposed:** `db` publishes no port and sits only on the `internal` network (`internal: true`, no route out). It gets only `POSTGRES_USER` and `POSTGRES_PASSWORD` (by interpolation), never the env file. `edge` is an ordinary bridge, so it carries the proxy's ACME and the backend's OIDC-key traffic; the worker reaches out through `egress`.
- **Digest pinning:** set `BACKEND_IMAGE`, `WORKER_IMAGE` and `FRONTEND_IMAGE` to `...@sha256:...` in the env file (unset: images are built from the repo), then `pull` and `up -d --wait --no-build` (never `--build`, which would build the checkout instead). Rolling back ReleaseGuard itself means changing a digest and running those two again. `release.yml` (below) does this for every tag.
- Volumes: `db-data`, `caddy-data` (certificates), `caddy-config`. `down -v` deletes the database: don't, in production.

## Release

Pushing a tag `vX.Y.Z` (or `vX.Y.Z-rc.1`) runs [`release.yml`](../.github/workflows/release.yml), with no manual step:

1. `images` (one job per image): checks the tag and that its commit is on `main`, builds backend, worker and frontend, checks they run as non-root, scans each with Trivy (pinned binary, same flags as `ci.yml`, `--scanners vuln`; the table is kept as artifact `trivy-<image>`), and **only after the scan passes** pushes `ghcr.io/hamdounisabri1/releaseguard-<image>:<tag>` and reads its digest. A HIGH/CRITICAL finding fails the job and nothing is pushed.
2. `deploy` (GitHub environment `production`): `ssh` with `StrictHostKeyChecking=yes` to the VPS, where `authorized_keys` forces `releaseguard-deploy <checkout>` ([`scripts/deploy.sh`](scripts/deploy.sh)). The client sends only `<tag> <backend-ref> <worker-ref> <frontend-ref>`; the script refuses anything not matching `vX.Y.Z` and `ghcr.io/hamdounisabri1/releaseguard-<role>@sha256:<64 hex>` (exit 2, no git or docker call), takes a lock, then fetches that one tag (forced, so a tag moved upstream never blocks later deploys) and `main`, refuses a tag whose commit isn't on `main` (no rollback needed: nothing changed yet), dumps the running database to `.git/releaseguard-predeploy/` (`pg_dump -Fc`, mode 600, the 3 newest kept plus the one taken before a failed deploy, which retries never replace; a failed dump, a compose error or a stopped `db` stops the deploy before anything changed, and only a first start with no `db` container skips it), checks it out detached, saves the last healthy `.env` as `.env.prev` (mode 600) and its commit, but not while the previous deploy failed (so a retry can't overwrite the good state), pins the three digests in `.env`, runs `pull` and `up -d --wait --no-build` (the `migrate` service runs `alembic upgrade head`) and checks `https://$SITE_DOMAIN/healthz`.
3. Smoke step (last step of `deploy`, so `production` is entered once): `curl -fsS --retry 10 https://$RELEASEGUARD_DOMAIN/healthz` from the runner. A failed deploy or smoke fails the run.

**Configuration** (set once, 22 Dec 2026): environment `production` with a deployment tag policy `v*` (a branch can't deploy); secrets `VPS_SSH_KEY` (a dedicated ed25519 key, used for nothing else) and `VPS_KNOWN_HOSTS` (`<VPS_HOST> <contents of the VPS's own /etc/ssh/ssh_host_ed25519_key.pub>`, read on the VPS or checked against the fingerprint shown in the provider's console, never an unchecked `ssh-keyscan`); variables `VPS_HOST`, `VPS_USER`, `RELEASEGUARD_DOMAIN`. Run `gh api -X PUT repos/hamdounisabri1/releaseguard/environments/production` plus a `v*` tag policy again if the environment is deleted. The VPS side (script copy, `authorized_keys` line) is in [docs/DEPLOY.md § Releases](../docs/DEPLOY.md#6-releases).

- **Rollback by digest:** on a failed or bad deploy, the script prints the command: back to the last healthy commit (`git checkout --detach <sha>`), `cp .env.prev .env`, `pull`, `up -d --wait --no-build --no-deps proxy frontend backend worker` (`--no-deps` skips `migrate`: the old image's `alembic upgrade head` can't read a newer schema). If the old release can't run on the newer schema, restore the pre-deploy dump the message names (`.git/releaseguard-predeploy/`, procedure in § Backups). To go back to an older release instead, run the workflow's deploy for that tag, or set the three `*_IMAGE` values of that release in `.env` by hand and run the same `pull` and `up`. The database schema is **not** downgraded: a release's migration stays applied, so keep migrations backward compatible for one release.
- **What the deploy key does not check:** the script verifies that the tag's commit is on `main`, but only the *shape* of each digest, not which workflow built the image. So keep the tag ruleset applied (`infra/github/setup-repo.sh`, `ruleset-tags-releaseguard.json`) and the `production` environment protected; build attestations verified by the script would close the gap.
- **Packages must be pullable by the VPS:** the images carry the `org.opencontainers.image.source` label, so GHCR links them to this repository. If the first `pull` is denied, make each `releaseguard-*` package public (or add a read token on the VPS) once.
- Tests of the script: `uv run --no-project --with pytest pytest infra/tests/test_deploy_sh.py` (fake `git`, `docker`, `curl`, `flock`). The workflow is linted with `uvx --from actionlint-py actionlint`. The first real tag run is the end-to-end check.

## Monitoring

Optional (SCRUM-98). `docker-compose.monitoring.yml` is an overlay on either compose file (Docker Compose 2.23.1 or later). Prometheus scrapes the backend's `GET /metrics` on the compose network, and Grafana shows the provisioned dashboard **ReleaseGuard**: deployments by status, the job queue (pending, running, dead, oldest due job), the worker's heartbeat age and environment health.

`/metrics` has no authentication, so it stays private: Caddy answers 404 for it, it isn't in the OpenAPI document, and it holds installation-wide counts only (no names or ids). Prometheus publishes no port and Grafana listens on `127.0.0.1` only (port `GRAFANA_PORT`, default 3001). Log in as `admin` with `GRAFANA_ADMIN_PASSWORD`; the overlay refuses to start without it.

```bash
# Dev: set the variable in your shell
GRAFANA_ADMIN_PASSWORD=<password> docker compose -f infra/docker-compose.yml -f infra/docker-compose.monitoring.yml up -d --wait
# Production, on the VPS, with GRAFANA_ADMIN_PASSWORD in its own file, .env.monitoring (chmod 600, git-ignored).
# Not in .env: the backend and worker containers load that whole file.
# deploy.sh checks files out readable by the deploy user only, and Grafana runs as another user, so:
chmod a+r infra/monitoring/releaseguard-dashboard.json
# Recreates the backend to put it on the scrape network.
docker compose --env-file .env --env-file .env.monitoring -f infra/docker-compose.prod.yml -f infra/docker-compose.monitoring.yml up -d --wait --no-build --no-deps backend prometheus grafana
```

On the VPS, open a tunnel from your machine (`ssh -L 3001:127.0.0.1:3001 <user>@<vps>`), then browse to `http://127.0.0.1:3001`.

**Run both production commands (`chmod`, then `docker compose`) again after every release deploy or rollback:** `deploy.sh` recreates the backend from the production file alone, which takes it off the scrape network (the dashboard's "Metrics scrape" panel shows `down`). Grafana keeps no data volume: the dashboard and the password come from this repo and the environment each time the container is created, so save dashboard changes to `monitoring/releaseguard-dashboard.json`. To remove it: the same env and compose files with `rm -s -f prometheus grafana`.

## Backups

`scripts/backup.sh` dumps the `db` service (`pg_dump -Fc`, files mode 600) to `<dest>/daily/rg-<UTC stamp>.dump`, copies Sunday dumps to `weekly/`, keeps 7 daily and 4 weekly, and copies the new dump off-host (`rsync`, else `scp`, both with `BatchMode=yes` and `StrictHostKeyChecking=yes`, so add the backup host's key to `known_hosts` first) to `BACKUP_OFFHOST_DEST` (for example `user@backup-host:/srv/rg/`). Default `--dest`: `/var/backups/releaseguard` as root, else `~/backups/releaseguard`. Without `BACKUP_OFFHOST_DEST` it fails unless `--local-only` is passed. A failed run exits non-zero and writes one line to stderr and to `<dest>/backup.log`. The 7/4 retention applies to the local folders only: give the backup host its own clean-up (for example a `find /srv/rg -name 'rg-*.dump' -mtime +35 -delete` cron there).

```bash
# Nightly at 03:15, after the SCRUM-97 PR is merged and the checkout is updated (set BACKUP_OFFHOST_DEST in crontab):
15 3 * * * BACKUP_OFFHOST_DEST=user@host:/srv/rg/ /home/sabri/releaseguard/infra/scripts/backup.sh >/dev/null 2>&1
```

**Restore procedure** (also the restore test): `infra/scripts/restore.sh <dump>` loads the dump into a throwaway `postgres:17-alpine` container with a random password, on an internal network with no route out (`pg_restore --no-owner`), runs the running backend's image with `alembic current` against it, prints the row counts of `workspaces`, `users`, `deployments` and `audit_logs`, and removes the container, its data volume and the network on exit. Options `--env-file`, `--compose-file`, `--backend-image`. It never touches the live database. To restore for real: stop `backend` and `worker`, `pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d releaseguard` into the `db` container, then `up -d --wait`.

**Restore test, 22 Dec 2026, VPS** (scripts copied to `~/rg-scripts-test/`, live stack): backup 86,774 bytes, mode 600; restore ok, `alembic current` = `0016 (head)`, counts all 0 (no workspace created yet; the run below was made after `/setup`).

**Restore test, 31 Dec 2026, VPS** (scripts from the checkout, live stack): `backup.sh --local-only` wrote 210,466 bytes, mode 600; restore ok, `alembic current` = `0017 (head)`, workspaces=1, users=1, deployments=0, audit_logs=12. A localhost production install (Windows, Docker Desktop) also passed; its first attempt failed on the `restore.sh` start-up race fixed in SCRUM-159. The check against the seeded local dev stack is still to do.

## GitHub repository settings

`github/setup-repo.sh <owner/repo>` applies the same settings to `releaseguard` and `taskflow`. It is idempotent; re-run it after changing [`ruleset-main.json`](github/ruleset-main.json) or the label list. It needs `gh` logged in as a repo admin.

```bash
infra/github/setup-repo.sh hamdounisabri1/releaseguard
infra/github/setup-repo.sh hamdounisabri1/taskflow
```

- **Ruleset `protect-main`** (default branch): PR required, rebase-merge only, no force-push, no deletion, linear history, **no bypass actors** (admins included). 0 required approvals, because a solo developer can't approve their own PR.
- **Merge settings:** rebase-merge only, so `main` keeps every commit of the branch (each one needs a Conventional Commit message with the Jira key); head branches are deleted on merge.
- **Labels:** the set in [PROJECT_PLAN.md §5](../docs/PROJECT_PLAN.md#labels) (`area:*`, `type:*`, `sprint:0`…`sprint:6`, `p0|p1|p2`); GitHub's default labels are removed.
- **Required status checks** (releaseguard only, SCRUM-33): a second ruleset, `ci-required`, from [`ruleset-ci-releaseguard.json`](github/ruleset-ci-releaseguard.json). It requires the four `ci.yml` jobs (`backend`, `frontend`, `api-types`, `gitleaks`), bound to the GitHub Actions app (`integration_id` 15368) so no other app can post a passing status under those names. The script applies `ruleset-ci-<repo-name>.json` only when that file exists, so taskflow gets its own list once its CI exists. Renaming a CI job means updating this file and re-running the script; otherwise every PR waits forever for a check that never reports.
- **Release tags** (releaseguard only, SCRUM-96): a third ruleset, `protect-release-tags`, from [`ruleset-tags-releaseguard.json`](github/ruleset-tags-releaseguard.json). A pushed `v*` tag deploys through `release.yml`, so only the repository Admin role may create, move or delete one. `release.yml` and `deploy.sh` also refuse a tag whose commit isn't on `main`, as a second layer.
- **Emergency:** a direct push to `main` is rejected (GH013). If one is really needed, set the ruleset to *Disabled* in Settings → Rules → Rulesets, push, and re-run the script to restore it.

Rules: [infra.md](../.claude/rules/infra.md) · [security.md](../.claude/rules/security.md)
