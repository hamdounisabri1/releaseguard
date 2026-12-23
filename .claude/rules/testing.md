---
paths:
  - "backend/tests/**"
  - "frontend/**/*.test.ts"
  - "frontend/**/*.test.tsx"
  - "frontend/**/*.spec.ts"
  - "frontend/**/*.spec.tsx"
  - "frontend/e2e/**"
  - "**/playwright.config.*"
  - "**/conftest.py"
---

# Testing rules

## Layers (guide §14.9)
| Layer | Tool | Must cover |
|---|---|---|
| Unit | pytest | **Every** allowed state transition plus representative forbidden ones; every permission rule; policies; log sanitizer; AI response schema |
| Integration | pytest + real Postgres | Repositories, constraints (single active deployment, append-only triggers), approval → job → dispatch, job runner and sweeps, webhook handling, OIDC verification with a local JWKS |
| API | pytest + `httpx.AsyncClient` | Every router: **allowed, denied and cross-workspace** cases; a state-changing request with a foreign `Origin` returns 403 |
| E2E | Playwright | The demo journey: login → request → approve → status update → rollback |
| Frontend unit | Vitest + Testing Library | Status badges, formatters, hooks |

Targets: 100% of state-machine transitions and permission rules; ≥ 80% of the services package.

## Required failure-path tests
Each needs at least one test: GitHub dispatch timeout (retried, then consistent state) · dispatch retries exhausted → `failed` (`dispatch_failed`) · run never appears → `failed` (`run_not_found`) · lost webhook recovered by the reconcile sweep · invalid webhook signature · duplicate webhook delivery · out-of-order webhook event · invalid, expired or wrong-repository OIDC token · rejected approval · expired approval · stale approval (environment changed) · second decision by the same reviewer · self-approval blocked · a second active deployment in one environment returns 409 (from the index) · `Idempotency-Key` replay returns the same deployment · `UPDATE`/`DELETE` on `audit_logs` refused · unhealthy endpoint and threshold logic (one transient failure doesn't flip state) · verification timeout · SSRF-blocked health URL · rollback to an ineligible target · rollback workflow failure · AI provider unavailable (the deployment flow is unaffected) · prompt-injection fixture doesn't change the output schema.

Which test covers each one: [docs/reports/failure-paths.md](../../docs/reports/failure-paths.md) (update it when such a test is renamed or a scenario is added).

## Route-wide security sweeps (`backend/tests/test_security.py`)
- The sweeps read every `/api/v1` route from the app's OpenAPI document (FastAPI 0.165 keeps included routers lazy, so `app.routes` doesn't list them) and check each one: a foreign `Origin` → 403 on every write, no session → 401 everywhere, a Viewer → 403 on every write, another workspace's id → 404 on every route with a path parameter, and **no audit row or changed data** in each case.
- A new route is covered automatically. Its write body goes in `BODIES`, a new path parameter needs a resource in `_ids()`, and a deliberate exception (a public route, a cookie-less HMAC/OIDC endpoint) goes in `PUBLIC` or `CSRF_EXEMPT` with a reason. Never add `include_in_schema=False` to a real route: it would drop out of the sweep.

## Conventions
- Each test runs inside a transaction that is rolled back. Build data with factories (`factory_boy` or plain builders), not shared fixtures that change state.
- **Never call real GitHub or AI APIs in tests or CI.** Mock GitHub with `respx` and use recorded fixtures. Use a fake `AIService` provider.
  - An autouse fixture (`tests/network_guard.py`, wired in `conftest.py`) refuses resolution of, and connections to, anything but loopback, so a forgotten route fails the test with `OutboundNetworkBlockedError` rather than reaching GitHub.
  - Take GitHub routes from the shared `gh` fixture (`conftest.py`, `respx` on `API`, unmatched requests fail) and builders from `tests/github_fakes.py`; don't define a per-file `gh`.
  - Mint CI OIDC tokens with `LocalKeys().sign(ci_claims(application, **overrides))` (`tests/oidc_keys.py`): any claim can be overridden or added, and `None` drops it.
- **A refusal writes nothing:** every refused request (bad signature, bad or mis-bound token, duplicate delivery, invalid transition, 409) takes `before = table_counts(db)` (`tests/snapshots.py`: releases, deployments, events, audit, jobs, deliveries) and asserts it unchanged afterwards. A row the refusal must keep (the delivery recorded for de-duplication) is popped and checked on its own.
- Use real Postgres (CI service container), not SQLite. Partial unique indexes, triggers, `SKIP LOCKED` and constraints must actually run.
- Test the worker by calling the job runner and sweeps directly (one iteration at a time) with a frozen clock; don't sleep in tests.
- Name tests after the behavior: `test_reviewer_from_other_workspace_cannot_approve`.
- To check UI behavior in a real browser during development, use the `webapp-testing` skill.

## End-to-end tests (SCRUM-103)
- **Run:** `bash infra/e2e/run.sh` (arguments go to `playwright test`). Needs Docker, openssl and, in `frontend/`, `pnpm install` plus `pnpm exec playwright install chromium`. It starts the stack from nothing and removes it afterwards, volumes and the generated key included; a failure prints the service logs first. Traces are in `test-results/e2e/`. Tests are `frontend/e2e/*.spec.ts`; setup helpers are plain functions in `frontend/e2e/support.ts`.
- **Stack:** the dev compose file plus `infra/docker-compose.e2e.yml`, project `releaseguard-e2e` (frontend 3100, API 8100, db unpublished), so it never touches the dev stack or reads `.env`. `SITE_ORIGIN` is a placeholder and `CORS_ORIGINS` the frontend's origin; the app code is unchanged.
- **GitHub is a fake** (`infra/e2e/fake_github.py`, standard library, no host port); `GITHUB_API_URL` and `GITHUB_WEB_URL` point at it. A new route goes in its `ROUTES` table; an unknown one is a logged 404. The App key is generated per run; no key or secret is committed.
- **Connect wizard (SCRUM-137):** `connect-wizard.spec.ts` opens the setup pull request from the wizard. The fake lists two repositories and refuses the write token for `wizard-no-permission` (by id), which shows `needs_permission`. `.github/workflows/nightly.yml` runs the suite.
- **The test is GitHub's webhook sender:** once the page shows Deploying, `finishRun` posts an HMAC-signed `workflow_run` for the run id the worker stored.
- **Traps:** the deployment page doesn't poll while awaiting approval, so reload after a decision. An inbox card unmounts after its decision, so assert on `/deployments/{id}`. "Request deployment" is both the trigger and the submit button, so scope to the dialog. The status badge starts with a screen-reader "Deployment status:", so use `toContainText`. Never assert Queued or Verifying (they pass too fast). Before asserting a button is absent, wait for that page's content. Set an environment's policy before registering a release, or it deploys by itself.

## Lessons learned
- **A test that writes inside the repo must not run beside a check that scans that tree; prefer a tmp dir, otherwise order the gate.** Why: the post_edit hook tests create and delete `frontend/app/(hooktest-…)`, and `check.py gate` ran them in parallel with ESLint, which failed with ENOENT on the vanished folder. (2026-12-03, check.py gate ordering)
