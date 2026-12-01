# Security rules

ReleaseGuard has authority over production releases. These rules apply to all code.

## Authorization
- Enforce permissions in the **backend** (FastAPI dependency plus the service layer). Hiding a button in the UI is not authorization.
- Every query is filtered by the caller's `workspace_id`. Resources in another workspace return **404** (never confirm they exist). Use **403** for a role failure inside the caller's own workspace.
- **How:** routes declare `Depends(require_capability(Capability.X))` (or `require_role(...)`, both in `app/api/deps.py`, derived from the one matrix in `app/core/permissions.py`); services repeat the check with `app.services.authz.ensure_can` and turn a scoped miss into 404 with `found()`. Every public function in a tenant repository takes `(db, workspace_id, …)`; `tests/test_scoping.py` fails otherwise. Exempt, each with its reason in `UNSCOPED_REPOSITORIES`: `app/repositories/identity.py` (login and session lookups), `job_queue.py` (the worker's claims), `ci_identity.py` (`POST /releases/ci`, bound by the OIDC token) and `run_tracking.py` (webhooks and sweeps; writes after the lookup use the deployment's own `workspace_id`).
- Role matrix (guide §3.1): only **Admin** manages members, the GitHub integration and environment and approval policy. **Admin/Reviewer** approve. **Admin/Developer** request deployments and rollbacks. **Viewer** is read-only.
- Self-approval is blocked when the workspace setting `block_self_approval` is on. A reviewer can't decide twice on the same request. Stale or expired requests can't be decided.

## Authentication and sessions
- Hash passwords with argon2id. Sessions are server-side in Postgres (the `rg_session` cookie holds a random 256-bit token; the table stores only its SHA-256, so no `SESSION_SECRET` is needed; idle 12 h, absolute 7 days, rotated on login), sent as an `HttpOnly`, `Secure`, `SameSite=Lax` cookie. No JWT in `localStorage` (ADR-0007). Code: `app/services/auth_service.py`.
- Login failures (unknown email, wrong password, disabled user, no active membership) all return the **same** 401 `invalid_credentials`, and an unknown email still pays for one argon2 verification. An expired session returns 401 `session_expired` and its row is deleted. Protected routes take `CurrentPrincipal` from `app/api/deps.py`.
- **Login throttling** (SCRUM-110, `login_attempts`): 5 failures per (email, client IP) and 30 per client IP in 15 min → 429 `too_many_attempts` + `Retry-After`, checked **before** the account lookup so known and unknown emails get the same answer. Log the reason only, never the email. The client IP comes from `request.client`, which `X-Forwarded-For` may set only through `ProxyHeadersMiddleware` for peers in `TRUSTED_PROXIES` (never `*`; required in production); never read that header anywhere else. Run uvicorn with `--no-proxy-headers`: its CLI otherwise trusts the header from loopback by itself. A success restarts the (email, IP) count by time, never by deleting failures (that would refund the per-IP budget). Normalize the email (strip, lowercase) **before** checking its length: lowercasing can lengthen a string.
- **CSRF:** the browser uses one origin (Caddy serves `/` and `/api`). Every unsafe method (`POST/PUT/PATCH/DELETE`) must carry an `Origin` (or `Referer`) equal to `SITE_ORIGIN`, otherwise 403. Only `POST /github/webhooks` (HMAC) and `POST /releases/ci` (OIDC) are exempt, because they don't use cookies.
- Session secrets, GitHub App private key, webhook secret and AI key are **backend/worker only**. Never prefix them `NEXT_PUBLIC_*`. The only public variable is `NEXT_PUBLIC_API_BASE_URL`.

## GitHub and webhooks
- Validate `X-Hub-Signature-256` with HMAC-SHA256 and `hmac.compare_digest` **before** parsing the body. Reject a missing or invalid signature with 401; an unset `GITHUB_WEBHOOK_SECRET` refuses every delivery. Bodies over 1 MB → 413. Code: `app/core/webhooks.py`, `app/api/v1/github.py`, `app/services/github_webhook_service.py`.
- A `workflow_run` event moves a deployment only when its `run-name` names it and the run matches the workspace's **active** installation id, the application's repository id, its deploy workflow path and the stored run id; anything else is logged (`mismatch`) and answered 200. The lookup by run-name is the unscoped `app/repositories/run_tracking.py`.
- De-duplicate by `X-GitHub-Delivery` (`webhook_deliveries.delivery_id` unique). A duplicate returns 200 and does nothing.
- Use short-lived installation tokens, cached and refreshed before they expire. Never use personal access tokens in app code.
- Request only the GitHub App permissions the workflows need: Actions RW, Contents R, Metadata R. Subscribe to `workflow_run` only.
- **The install callback's `installation_id` is untrusted** (browser redirect). Being an installation of our App proves nothing about who controls it, so (SCRUM-113):
  - **State** (single use, used up before anything else, so a later 409 doesn't hand it back): Connect (`POST /integrations/github/install-state`) stores a `secrets.token_urlsafe(32)` state's SHA-256 on the Admin's session, for 10 minutes. The callback claims it with one atomic `UPDATE … RETURNING` **before any other work**. A missing, replayed, expired or other session's state → 403 `invalid_install_state`, and nothing is written (`identity.claim_github_install_state`).
  - **Ownership:** the callback carries GitHub's OAuth `code` (App setting "Request user authorization (OAuth) during installation"). The link stays `pending` until the worker (`app/worker/handlers/github_installation.py`, `GitHubAppClient.verify_user_installation`) exchanges the code for a user token and proves **control**, not just visibility. Read access to one covered repository is enough to be listed in `GET /user/installations`, so the check also requires:
    - for a personal account, that account `id` equals `GET /user`'s;
    - for an organization, admin on **every** repository the installation covers: `GET /user/installations/{id}/repositories` shows `permissions.admin` on each one and lists as many as `GET /installation/repositories` (one read-only installation token, dropped from the cache when refused).

    Anything else → `invalid`. No new App permissions are needed (org membership would need Members).
  - **No user token kept:** the user token is revoked right after that one read, and it is only ever a local variable: never stored, cached, logged or put in an exception. The App never acts as a user otherwise. `integrations.oauth_code` is cleared on every outcome and allowed only on `pending` rows (CHECK). It is never returned by the API.
  - **The page:** Settings never posts a link without both `code` and `state` (`frontend.md`).
  - Only `active` integrations (`integrations.get_active_github`) may be used for GitHub calls. An installation linked to one workspace is refused for every other one by the partial unique index, with a 409 that doesn't name the holder.
- **CI release registration** uses GitHub Actions OIDC, not a shared secret. Verify the JWT signature against GitHub's JWKS plus `iss`, `aud` (`GITHUB_OIDC_AUDIENCE`) and `exp`, then require `repository_id` = the application's repository id, `workflow_ref` = its CI workflow on the default branch or a tag, and `sha` = the body's commit SHA, plus `run_id` = the body's `workflow_run_id`, `event_name` in `push`/`workflow_dispatch` (never `pull_request_target` or `workflow_run`), and the body's `branch` (if sent) = the token's `ref`; one release per CI run (partial unique index). Any mismatch → 401/403 and nothing is written (ADR-0006). RS256 only; an unset `GITHUB_OIDC_AUDIENCE` refuses every token. Log the refusal reason, never the token. Code: `app/core/oidc.py`, `app/services/release_service.py`; tests sign tokens with a local JWKS (`tests/oidc_keys.py`).

## Deployment safety
- Never run shell commands to deploy. The backend only sends `workflow_dispatch` with the fixed inputs `release_id`, `image_digest`, `environment` and `deployment_id`. User input and AI output must never become commands, repositories, refs or targets.
- Dispatch only into a repository of the installation's own account (`repository_owner` = `integrations.account_login`, case-insensitive); anything else fails the deployment (`dispatch_failed`, `repository_not_in_installation`). A retried dispatch adopts an existing run only if its `run-name`, workflow path, branch and `workflow_dispatch` trigger all match.
- Deploy by **digest** (`sha256:…`), never by a mutable tag. Workflows check that the digest matches the approved release.
- Check that each incoming workflow run matches the deployment's expected repo, workflow and `run-name`.
- At most one active deployment per environment: rely on the partial unique index, never on application-level checks alone.
- **SSRF guard for health URLs:** `http`/`https` only; resolve the host and refuse private, loopback, link-local and multicast addresses (unless `HEALTH_CHECK_ALLOW_PRIVATE=true`, local dev only); no redirects; cap the response size; validate on save **and** before every request.
- `audit_logs` and `deployment_events` are append-only (DB trigger). Never write code that updates or deletes them.

## Data handling
- Logs never contain secrets, tokens, cookies or full webhook payloads. Redact before logging.
- Database errors: the engine uses `hide_parameters=True`, and the 500 handler logs a `DBAPIError` as its driver class, SQLSTATE and stack frames only, **never its message** (Postgres echoes row values there, e.g. a unique violation's `DETAIL: Key (token_hash)=…`).
- Settings validation errors: `Settings` sets `hide_input_in_errors=True`, because a startup error otherwise prints the whole input, i.e. every `.env` value (webhook secret, database password). Keep it on any new settings model.
- `repository_id` binds CI OIDC tokens to an application (ADR-0006): changing `repository_owner`/`repository_name` must restate `repository_id` (422 `repository_id_required` otherwise).
- Anything sent to the AI provider goes through the sanitizer first (see `ai.md`).
- Commit no secrets: use `.env` (git-ignored), GitHub encrypted secrets, and a `chmod 600` env file on the VPS. Secret scanning: **`pre-commit` runs gitleaks on the staged changes of every commit** (`.pre-commit-config.yaml`; run `pre-commit install` once per clone) and blocks on findings. The `.claude/hooks/pre_bash.py` hook also runs it on Claude's `git commit` when a `gitleaks` binary is on `PATH`. Never bypass a finding with `--no-verify`: remove the secret, and rotate it if it was ever pushed. Still review `git diff --staged` before committing.
- Never read `.env`, `*.pem` or `*.key` files (they are denied in `.claude/settings.json` and blocked in the Bash hook). Edit `.env.example` instead.

## Review
- Which reviews a change needs is set by the tier table in `git-workflow.md` (§ Pull requests and review tiers): `/security-review` for auth, sessions, OIDC, webhook HMAC, tokens, SSRF or the AI sanitizer, and the `release-safety-reviewer` agent for every tier-3 path.
