---
paths:
  - ".github/**"
  - "backend/app/services/github*"
  - "backend/app/services/github/**"
  - "backend/app/api/v1/github*"
---

# GitHub Actions and GitHub App rules

## ReleaseGuard's own workflows (`.github/workflows/`)
- `ci.yml` (all PRs and pushes to `main`; SCRUM-33): jobs `backend` (Ruff, mypy, Alembic up/down/up + check, pytest with a Postgres service), `frontend` (ESLint, `tsc`, Prettier, Vitest, `next build`), `api-types` (generated `frontend/types/api.ts` matches the backend) and `gitleaks` (full history, checksum-verified binary). The job names are the required checks in `infra/github/ruleset-ci-releaseguard.json`: rename one only together with that file, then re-run `setup-repo.sh`.
- Triggers: `pull_request` and `push` only. Never `pull_request_target` or `workflow_run` for anything that runs repository code.
- Top-level `permissions: {}`; each job grants itself only what it needs (`contents: read` for CI). `actions/checkout` always with `persist-credentials: false`.
- Pin every action (first-party too) to a full commit SHA with the version in a trailing comment, choosing a release at least two weeks old. Pin tool versions (`UV_VERSION`, `GITLEAKS_VERSION`) in the workflow `env:`; download binaries only with checksum verification.
- No `${{ }}` expressions inside `run:` scripts: pass values through `env:` and use `"$VAR"`. Lint workflows with `uvx --from actionlint-py actionlint`.
- `release.yml` (main or tags): build images → **Trivy, fail on HIGH/CRITICAL** → push to GHCR → SSH deploy (`compose pull`, `alembic upgrade head`, `up -d`) → smoke test `/healthz`.
- `nightly.yml` (optional): full Playwright E2E plus a backup restore test.
- Pin third-party actions to a full commit SHA. Set the minimal `permissions:` per job. Secrets come only from GitHub encrypted secrets.

## TaskFlow workflows (separate `taskflow` repo)
| File | Trigger | Rule |
|---|---|---|
| `ci.yml` | push / PR | lint, test, Trivy, build, push to GHCR, capture the **digest**; on the default branch or a tag, register the release at `POST /api/v1/releases/ci` with an **OIDC token** (`permissions: id-token: write`, audience = `GITHUB_OIDC_AUDIENCE`). No shared secret |
| `deploy.yml` | `workflow_dispatch` **only** | Deploy one digest to one environment. Used for **every** environment and for rollback (ADR-0005). Never rebuilds source |

- `deploy.yml` inputs are exactly `release_id`, `image_digest`, `environment` (`type: choice`: `development`, `staging`, `production`) and `deployment_id`. Accept no free-form commands. Validate `image_digest` against `^sha256:[0-9a-f]{64}$` before use, and pass inputs through `env:`, never interpolated into `run:` scripts.
- `run-name: deploy-${{ inputs.deployment_id }}`. The job sets `environment: ${{ inputs.environment }}`, so GitHub environment protection (required reviewers, deployment-branch rule) and environment-scoped secrets apply to production as a second layer.
- Pull images by digest (`ghcr.io/<owner>/taskflow@sha256:…`) and fail if the pulled digest differs.
- There are no `staging-deploy.yml`, `production-deploy.yml` or `rollback.yml` files; don't add them.
- `ci.yml` installs Trivy as a pinned binary checked against a **hard-coded sha256** (`TRIVY_SHA256`), not `trivy-action`. It uses `--ignore-unfixed`, and the Dockerfile's runtime stage applies Debian security updates, so only findings that can be fixed fail. It reads the digest from the registry after the push (`buildx imagetools inspect`). Registration (`register` job, `id-token: write` only) is skipped with a warning while the repository variable `RELEASEGUARD_URL` is unset. Once it's set, any refusal fails the run. `RELEASEGUARD_OIDC_AUDIENCE` must equal `GITHUB_OIDC_AUDIENCE`. A re-run reuses the image its first attempt pushed: a rebuild has a new digest, and ReleaseGuard refuses that for the same version (409). Pushes get one concurrency group per run, because GitHub cancels a *pending* run in a shared group and that commit would never become a release.
- `deploy.yml` refuses a run whose `github.triggering_actor` isn't the repository variable `RELEASEGUARD_DISPATCH_ACTOR` (ReleaseGuard's App bot), so nobody deploys around the approval gate. It also refuses a run created more than 30 minutes ago (`MAX_RUN_AGE_SECONDS`, below `DEPLOY_TIMEOUT_SECONDS`): ReleaseGuard may have given up on that run and dispatched a newer one. It has no concurrency group either. One deploy per environment comes from ReleaseGuard's partial unique index and the host script's `flock`. All three GitHub environments allow only `main` and have no required reviewers, because a paused run would hit `DEPLOY_TIMEOUT_SECONDS`.

## Setup pull request templates (SCRUM-118)
- The files the setup pull request adds to a user's repository (`deploy.yml`, plus the `register` job for their CI) are rendered by `app/services/setup_templates.py` from `app/templates/setup/*.tmpl` (`deploy_ssh_compose`, `deploy_custom`, `register_job`), loaded with `importlib.resources`. The backend has no production image yet (compose bind-mounts the source), so the Dockerfile task must copy `app/templates/`.
- They keep the TaskFlow contract above: the four inputs with `environment` a `choice` of the rendered names, the run-name, `permissions: {}`, inputs through `env:` only, the digest regex, only the App's bot (`triggering_actor`), a 30-minute age limit (counted from the run's creation, so required environment reviewers must decide within it: recommend none) and a default-branch-only ref check (also recommend a deployment-branch policy on each environment, set by hand), pulled by digest. The **custom** method has the same guards and one deploy step marked `# RELEASEGUARD: replace this step` that runs `exit 1`, so it never looks deployed. Deploy keys, hosts and secrets stay manual (ADR-0008).
- **Only allowlist-validated values are rendered** (owner, repository name, environment names, bare https origin, OIDC audience, bot login, method), checked with `re.fullmatch` before anything is written. A refusal is `SetupTemplateError(field, code)` and never carries the value. Placeholders are `@RG_<NAME>@`; an unknown or left-over marker fails the render. Never add a placeholder that takes free text, and never put a value into a `run:` script. **The one exception** is `@RG_ENVIRONMENT_CASE@` in the validate step's `case "$TARGET_ENV" in` line: environment names only, already `re.fullmatch`ed against `[a-z0-9][a-z0-9_-]{0,49}`. Never loosen that pattern without first moving the check to `env:`.
- Golden files in `backend/tests/golden/setup/` pin the exact output; regenerate on purpose with `RG_UPDATE_GOLDEN=1 uv run pytest tests/test_setup_templates.py` and review the diff. Change a template and its golden file in the same commit.

## GitHub App (backend side)
- Use a separate development App (webhooks through a smee.io or cloudflared tunnel) and a production App.
- Local webhooks come through a **smee.io** channel ([GITHUB_APP_SETUP.md § Run the webhook tunnel](../../docs/GITHUB_APP_SETUP.md#run-the-webhook-tunnel)). smee re-serializes the JSON body, so a delivery containing `\uXXXX` or `\/` escapes or big numbers fails the HMAC check locally. Confirm through a cloudflared tunnel before debugging the endpoint, and never relax the signature check to suit a tunnel.
- Permissions: Actions read/write, Metadata read, and Contents, Pull requests and Workflows write for the setup pull request only ([ADR-0008](../../docs/adr/0008-github-app-permissions-for-setup-pull-requests.md)). Nothing else: no Administration, Secrets or Environments.
- The setup pull request (SCRUM-119, `GitHubAppClient.open_setup_pull_request`) is the only code that writes to a repository: one token with `SETUP_PR_PERMISSIONS` scoped to that repository, the repository read by id (`GET /repositories/{id}`, current name used from then on, owner must be unchanged), Git data API only (tree on the default branch's head → commit → `refs/heads/releaseguard/setup`, created or force-updated by `_write_setup_ref`, so commits pushed to that branch are replaced), then one open pull request from that branch (looked up by head only) into the current default branch, updated and retargeted on a retry. A default branch named `releaseguard/setup` is refused before any write. A token mint whose 422 says the repository isn't accessible is `repository_not_in_installation`; any other missing permission (token mint 403/422, or a 403 that isn't a rate limit: `retry-after` or `x-ratelimit-remaining: 0` make it transient) is `needs_permission`.
- Events: `workflow_run` only. Handle them idempotently by delivery ID. Accept an event only if its repository id, workflow path and `run-name` match the deployment. Out-of-order events must not move a deployment backwards (the state machine rejects them; log and ignore).
- Only the **worker** calls GitHub (`app/services/github_client.py`, pinned to REST API version `2026-03-10`, whose dispatch answers 200 with `workflow_run_id` and `html_url`). Store the returned run id and URL; the reconcile sweep reads runs by id when a webhook is missing.
- Look up the current REST API (`workflow_dispatch`, runs, job logs) with **context7** or the GitHub docs before coding against it.
