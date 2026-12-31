# ReleaseGuard: Project Plan

| Item | Value |
|---|---|
| Team | 1 full-stack developer (owns frontend, backend, DevOps and AI) |
| Schedule | **No deadline** (since 2 Dec 2026). Sprints run in order, each until its last Task is Done; the next one starts at once. The real start and close date of every sprint is recorded in [§3](#3-sprint-dates) |
| Sizing | Every Task is sized in hours next to its checkbox, *(1 h)*, and split when it's over 2 h. Sizes show how big a Task is; they are not a timetable |
| Started | Mon 23 Nov 2026, Sprint 0 |
| Finish | MVP `v1.0.0` + live demo when Sprint 6 closes |
| Spec | [ReleaseGuard_Project_Specification.pdf](ReleaseGuard_Project_Specification.pdf) |
| Team reference | [DEVELOPMENT_LIFECYCLE.md](DEVELOPMENT_LIFECYCLE.md) (architecture, stack, data model, process) |

---

## 1. Goal

Deliver **one convincing end-to-end release path** for the TaskFlow sample app:

```text
register release → deploy to staging → request production → reviewer approves
→ dispatch GitHub Actions → verify health → (unhealthy) → manual rollback to prior digest
```

Everything must be **real**: real GitHub Actions runs, real GHCR images, real HTTP health checks. Each sprint ends with a working slice that can be demoed. The project is "done" when every [MVP acceptance criterion](#7-mvp-acceptance-checklist) is met and the [demo script](DEVELOPMENT_LIFECYCLE.md#172-demo-script--10-minutes) runs end to end on the deployed instance.

---

## 2. Scope

### In v1
- One workspace with multiple users and 4 roles (Admin, Developer, Reviewer, Viewer)
- GitHub repository integration only, through a GitHub App
- Development, staging and production environments
- Docker target apps and GHCR image references (by **digest**)
- Release registration and deployment history
- Production approval and rejection, plus an audit log
- HTTP health checks and environment health status
- Manual rollback to an earlier successful artifact
- AI failure summaries and basic release notes
- Docker Compose deployment of ReleaseGuard to one VPS
- **Connect repository** (Sprint 2, health URL test in Sprint 4): any user connects their **own** repository from the UI. ReleaseGuard opens a setup pull request with the release-registration step and a `deploy.yml` that follows the dispatch contract, then shows a live checklist until the first deployment succeeds. TaskFlow stays our test app only; nothing here depends on it
- **Self-hosting setup** (Sprint 6): anyone can clone ReleaseGuard and run their own instance (API, worker, database, UI) with one command, then finish setup in the browser: first Admin, GitHub App created from the UI, system status page

### Not in v1
Kubernetes · multiple CI/CD or cloud providers · canary and blue-green · automatic rollback · enterprise multi-tenancy and a policy language · distributed tracing and centralized logging.

### Later extensions (backlog only)
Kubernetes target · canary and blue-green · email and chat notifications · release windows and change freezes · two-person approval and staging soak-time rules · Prometheus and Grafana · automatic rollback recommendations.

---

## 3. Sprint dates

Only **real** dates are recorded: when a sprint starts and when it closes, from the Jira board. There are no planned dates or deadlines (dropped on 2 Dec 2026). `jira.py sprint-close` prints both timestamps; the close PR writes them here, in the sprint heading and in the retro (`jira-workflow.md` §4).

| Sprint | Epic | Started | Closed | Tag |
|---|---|---|---|---|
| 0 Setup | SCRUM-5 | Mon 23 Nov 2026 | Tue 24 Nov 2026 | none |
| 1 Foundation | SCRUM-12 | Thu 26 Nov 2026 | Sat 28 Nov 2026 | `v0.1.0` |
| 2 Releases and tracking | SCRUM-13 | Sat 28 Nov 2026 | Tue 8 Dec 2026 | `v0.2.0` |
| 3 Approval engine | SCRUM-14 | Tue 8 Dec 2026 | Wed 9 Dec 2026 | `v0.3.0` |
| 4 Health and rollback | SCRUM-15 | Wed 9 Dec 2026 | Fri 11 Dec 2026 | `v0.4.0` |
| 5 AI assistant | SCRUM-16 | Fri 11 Dec 2026 | Thu 17 Dec 2026 | `v0.5.0` |
| 6 DevOps delivery and polish | SCRUM-17 | Thu 17 Dec 2026 | open | `v1.0.0` |

### Plan history

> **Design revision (23 Nov 2026):** the checklists below follow the reviewed architecture ([ARCHITECTURE_REVIEW.md](ARCHITECTURE_REVIEW.md), ADRs 0001–0007). The main changes: the worker and jobs table move to **S2** (staging dispatch needs them), TaskFlow has **one `deploy.yml`** (S4 needs no rollback workflow), approvals live on the deployment (no `approval_requests` or `rollback_events` tables), and releases register through **GitHub OIDC**.

> **Schedule changes (24 and 25 Nov 2026, superseded on 2 Dec):** Sprint 0 ran over and Sprints 1–6 were planned in Jira up front (Epics SCRUM-12…17, Tasks SCRUM-18…109). On 25 Nov the plan was compressed to 7 days with hour estimates against a daily timetable and an MVP date of Wed 2 Dec 2026. Structural changes from that pass: the `health_checks` migration is part of SCRUM-68, "never change the original failed deployment" is part of SCRUM-71, "status vs. health visually distinct" is part of SCRUM-74, and `compare_deployment_failures` is its own `p2` Task (SCRUM-85).

> **Scope change (1 Dec 2026):** the **GitHub repository picker** joins the MVP at the developer's request (Tasks SCRUM-114…116, 3.5 h), placed in **Sprint 2** right after SCRUM-113 because it extends the GitHub integration built there (SCRUM-43, 50) and depends only on SCRUM-113. After Connect, the worker syncs the repositories the App installation can access; Admins and Developers pick one in New application instead of typing owner/name, and `repository_id` (needed for CI OIDC registration) is filled automatically. Typed entry stays as the fallback. SCRUM-114 is blocked by SCRUM-113 (installation ownership), so a workspace can never list a foreign installation's repositories.

> **Re-plan without a deadline (2 Dec 2026):** at the developer's request the project has **no deadline**: sprints run until their Tasks are Done, and only their real start and close dates are tracked ([table above](#3-sprint-dates)). The daily timetable, the 10-hour day, the buffer and the cut list are gone; hour sizes stay. Two new features join the plan, each placed where it belongs instead of at the end. Today a self-hoster edits `.env` and registers the GitHub App by hand ([GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md)), and a user wires their repository by hand from the TaskFlow example; afterwards both happen in the UI.
> - **Connect repository** → Sprint 2 after the repository picker (SCRUM-117…125), because it extends the GitHub integration and the dispatch contract built there; the health URL Test (SCRUM-126) → Sprint 4, after the SSRF guard and health checks it needs.
> - **Self-hosting setup** → Sprint 6 (SCRUM-127…136, Playwright SCRUM-137), next to the production Compose stack; SCRUM-95 now registers the production App through the new manifest flow.
>
> What stays manual by design: a server with Docker (and a domain for TLS and webhooks), `git clone` + `./setup.sh`, the confirm click on GitHub when the App is created or installed, merging the setup pull request, and the user's own deploy target and its credentials.

---

## 4. Sprint breakdown

Each Task carries its size in hours next to its key, *(1 h)*. Each sprint heading shows its real start and close dates ([§3](#3-sprint-dates)); a sprint runs until its last Task is Done. Every sprint ends with a tagged release (`v0.N.0`), a 10-minute self-demo recording or notes, and a short retro note in `docs/retros/`.

### Sprint 0: Setup (Mon 23 – Tue 24 Nov 2026) · Epic SCRUM-5 ✓
- [x] SCRUM-6 Create the `releaseguard` repo (monorepo layout per [section 5.6 of the guide](DEVELOPMENT_LIFECYCLE.md#56-repository-layout)) and a separate `taskflow` repo
- [x] SCRUM-7 Protect `main` (ruleset `protect-main`, [infra/README.md](../infra/README.md#github-repository-settings)), add PR template, labels, and the Jira `SCRUM` board with the Sprint 0 Epic (the Epics, Tasks and board sprints for Sprints 1–6 are then created up front in one pass; see [§5](#5-work-tracking))
- [x] SCRUM-8 Register a **development GitHub App** (Actions: read/write, Contents: read, Metadata: read at the time; ADR-0008 later added Contents, Pull requests and Workflows write; webhook event `workflow_run` only). Steps: [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md)
- [x] SCRUM-9 Set up a webhook tunnel (smee.io or cloudflared). *smee.io chosen; runbook in [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md#run-the-webhook-tunnel).*
- [x] SCRUM-10 `pre-commit` with Ruff, ESLint, Prettier and gitleaks; `.editorconfig`; `.env.example`
- [x] SCRUM-11 Write ADR-0001 (modular monolith) and ADR-0002 (deploy by digest). *Drafted 23 Nov in [docs/adr/](adr/) together with ADRs 0003–0007 from the architecture review; final review 24 Nov.*

---

### Sprint 1: Foundation (Thu 26 – Sat 28 Nov 2026) → `v0.1.0` · Epic SCRUM-12 ✓
**Goal:** a user can sign in, create an application and configure its three environments.

**Backend**
- [x] SCRUM-18 FastAPI app skeleton: `core/config.py` (pydantic-settings), `core/security.py`, `core/permissions.py`, the `api/v1` router layout, a standard error shape, and the **Origin-check CSRF middleware** ([ADR-0007](adr/0007-server-side-sessions-and-csrf.md))
- [x] SCRUM-19 *(2 h)* SQLAlchemy 2.0 models and the first Alembic migration: `users`, `workspaces`, `workspace_members`, `sessions`, `applications`, `environments` (health fields + `policy` JSONB + health state), `audit_logs` with the **append-only trigger**; `workspace_id` and composite FKs on every tenant table
- [x] SCRUM-20 *(1.5 h)* Auth: argon2id, server-side sessions (hashed id, idle and absolute timeout, rotate on login), `HttpOnly`/`Secure`/`SameSite=Lax` cookie, login, logout and `me`
- [x] SCRUM-21 *(1 h)* RBAC dependency: `require_role(Role.ADMIN, …)` plus workspace scoping on every query
- [x] SCRUM-22 *(30 min)* Audit log helper, `record_audit(actor, action, target, details)`, used by every state-changing service
- [x] SCRUM-23 *(1.5 h)* Application CRUD and archive; environment CRUD (auto-create dev, staging and prod with default policies: dev auto-deploy, staging promote from dev, prod requires approval and promotes from staging)
- [x] SCRUM-24 *(30 min)* `/healthz` and `/readyz`; request-ID middleware; structlog JSON logging
- [x] SCRUM-25 *(30 min)* Seed script (1 workspace, 4 users, TaskFlow app)
- [x] SCRUM-110 *(1.5 h)* Login throttling (found in SCRUM-20): `login_attempts` table, 5 failures per (email, IP) and 30 per IP in 15 min → 429 `too_many_attempts` + `Retry-After`; unknown emails throttled the same; `X-Forwarded-For` trusted only from Caddy

**Frontend**
- [x] SCRUM-26 *(1 h)* Next.js App Router + TypeScript + Tailwind + shadcn/ui; layout with sidebar and top bar
- [x] SCRUM-27 *(1 h)* API client in `services/`, types generated from OpenAPI (`openapi-typescript`), TanStack Query
- [x] SCRUM-28 *(1 h)* Login page; auth guard; dashboard placeholder
- [x] SCRUM-30 *(1.5 h)* Applications list (search, create, archive) and application details with environments tab
- [x] SCRUM-31 *(1 h)* Environment settings form (health URL, expected status, interval, timeout, threshold, verification rule)
- [x] SCRUM-29 *(30 min)* Shared empty, loading, error and permission-denied components

**DevOps**
- [x] SCRUM-32 *(30 min)* `infra/docker-compose.yml` for local development (db, backend, frontend)
- [x] SCRUM-33 *(1 h)* `ci.yml`: Ruff, mypy, pytest (Postgres service), ESLint, `tsc`, `next build`, Alembic check

**Tests**
- [x] SCRUM-34 *(1.5 h)* Unit tests for permission rules; API tests for login, RBAC (allowed and denied), **cross-workspace isolation**, a state-changing request with a foreign `Origin` (403), and an `UPDATE` on `audit_logs` being refused

**Definition of done:** a user signs in, creates TaskFlow and configures its three environments. A Viewer cannot edit. Another workspace's data cannot be reached. CI is green.

---

### Sprint 2: Releases and tracking (Sat 28 Nov – Tue 8 Dec 2026, closed) → `v0.2.0` · Epic SCRUM-13
**Goal:** a real CI run in the TaskFlow repo registers a release, ReleaseGuard deploys it to dev automatically and to staging on request, and both deployments are tracked live. Any user can connect their own repository from the UI; ReleaseGuard writes to it only through a setup pull request that a person merges.

**TaskFlow (sample app repo)**
- [x] SCRUM-35 *(30 min)* Minimal web app with `/health` (an env flag can force it to return HTTP 503, for the failure demo) and a Dockerfile
- [x] SCRUM-38 *(45 min)* `ci.yml`: lint, test, Trivy, build, push to GHCR, capture **digest**, register the release with an **OIDC token** (`id-token: write`, audience `GITHUB_OIDC_AUDIENCE`)
- [x] SCRUM-40 *(30 min)* `deploy.yml` for **every** environment (`workflow_dispatch`; inputs `release_id`, `image_digest`, `environment`, `deployment_id`; `run-name: deploy-${{ inputs.deployment_id }}`; job `environment: ${{ inputs.environment }}`; pull by digest and check it)
- [x] SCRUM-39 *(30 min)* Deploy target: TaskFlow Compose projects per environment on the VPS (or a free container host) over SSH, pulling by digest

**Backend and worker**
- [x] SCRUM-36 *(30 min)* Migration: `releases`, `deployments` (incl. the **partial unique index** on active statuses), `deployment_events` (append-only), `integrations`, `webhook_deliveries`, `jobs`
- [x] SCRUM-41 *(45 min)* Worker: entrypoint and container, job runner (`FOR UPDATE SKIP LOCKED`, backoff, `dead` after `max_attempts`), sweep loop ([ADR-0004](adr/0004-postgres-jobs-table.md))
- [x] SCRUM-44 *(45 min)* GitHub App service: JWT → installation token (cached), `httpx` + `tenacity`; **dispatch job** with `return_run_details`, storing run id and URL
- [x] SCRUM-45 *(45 min)* `POST /github/webhooks`: **HMAC-SHA256 validation with constant-time compare** before parsing, delivery-ID idempotency, run matching (repo, workflow, `run-name`)
- [x] SCRUM-37 *(30 min)* Release registration: `POST /releases/ci` (OIDC verification against JWKS, claim binding to repository id, workflow and SHA) and manual `POST /releases`; unique `(application_id, version)`
- [x] SCRUM-42 *(45 min)* `deployment_service` with the **state machine** (`ALLOWED_TRANSITIONS`, `transition()` that writes events and audit entries and enqueues follow-up jobs); `current_deployment_id` set on entering Verifying
- [x] SCRUM-46 *(30 min)* Auto-deploy on release (dev policy) and `POST /deployments` for staging; Verifying → Succeeded is immediate until verification lands in S4
- [x] SCRUM-47 *(30 min)* Reconcile sweep: read stuck runs from the API; `run_not_found` after `DISPATCH_TIMEOUT_SECONDS`
- [x] SCRUM-43 *(15 min)* GitHub integration connect and disconnect (installation callback, store `installation_id`)

**Frontend**
- [x] SCRUM-48 *(30 min)* Releases list and release details (version, SHA, digest, source, workflow link, deployments)
- [x] SCRUM-49 *(30 min)* Deployment list (recent, per environment) and deployment details with **state timeline**; poll active deployments
- [x] SCRUM-50 *(15 min)* Settings → GitHub integration page

**GitHub repository picker** (added 1 Dec 2026, after SCRUM-113)
- [x] SCRUM-114 *(1.5 h)* Worker job `github.sync_repositories` + `installation_repositories` table: the repositories the App installation can access, synced after Connect (blocked by SCRUM-113)
- [x] SCRUM-115 *(1 h)* API: list and refresh the synced repositories (Admin/Developer); a callback for an active installation re-syncs; `POST /applications` fills `repository_id` from the synced list
- [x] SCRUM-116 *(1 h)* Repository picker in New application (typed entry kept as fallback) and the synced list on Settings → GitHub

**Connect repository** (added 2 Dec 2026, after the picker; the health URL Test is SCRUM-126 in Sprint 4)
- [x] SCRUM-117 *(30 min)* ADR-0008: GitHub App permissions for setup pull requests (Contents, Pull requests and Workflows write), **pull request only** (never a push to the default branch, enforced in the client and tested), no Administration; whether deploy keys are stored for the user (adds Secrets and Environments write) or stay a manual step. Until the manifest flow (SCRUM-130) includes them, the dev App's permissions change by hand in [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md). Updates `security.md`
- [x] SCRUM-118 *(1.5 h)* Workflow templates and renderer: the release-registration step for the user's CI workflow and a `deploy.yml` that follows the dispatch contract (the four inputs, `run-name: deploy-${{ inputs.deployment_id }}`, digest only, refuses any actor but the App's bot), for the deploy methods "SSH + Docker Compose" and "Custom" (a marked placeholder). Only validated values are rendered (repository, environment names, `SITE_ORIGIN`, audience, bot login). Failure paths: an environment name with `${{`, quotes or newlines is refused
- [x] SCRUM-119 *(2 h)* Setup pull request job `github.open_setup_pr` + `POST /applications/{id}/setup-pr` (202, audit `application.setup_pr_requested`): branch `releaseguard/setup`, the rendered files, one open pull request per application (a retry updates it), PR number and URL stored. Failure paths: missing permission → `needs_permission` with the link to accept it, the branch equals the default branch → refused, GitHub error → retried then shown
- [x] SCRUM-120 *(1.5 h)* Connection checklist `GET /applications/{id}/connection`, built only from data ReleaseGuard has: App installed and the repository in the synced list (SCRUM-114), `repository_id` filled, setup pull request open or merged (refreshed by a worker job, so no new webhook events), first release registered, first deployment succeeded. A failed deployment's known `deploy.yml` error points to the guide step that fixes it. Health URL items arrive with SCRUM-126
- [x] SCRUM-121 *(2 h)* Connect repository wizard on the application: connect GitHub → pick the repository → environments → deploy method → open the setup pull request. Manual steps (the deploy target's secrets) as numbered steps with copy buttons and bash and PowerShell tabs; empty, loading, error and permission-denied states
- [x] SCRUM-122 *(1 h)* The live checklist on the application page, green as each item happens, with the fix for each red item
- [x] SCRUM-123 *(1 h)* Integration: renderer refuses unsafe names, the setup job never pushes to the default branch, retry reuses the open pull request, missing permission, checklist states (GitHub mocked; the Playwright path is SCRUM-137)
- [x] SCRUM-124 *(1 h)* `docs/CONNECT_YOUR_REPOSITORY.md`: the contract (App installed, CI registration, `deploy.yml` inputs and `run-name`, digest only, actor check, environments, health URLs), rendered from the same templates as the UI, with TaskFlow linked as one working example
- [ ] SCRUM-125 *(2 h)* *dropped (ADR-0008: deploy keys stay manual); closed in Jira as won't-do on 8 Dec*. Was optional (`p2`), if ADR-0008 says so: deploy key generated in the browser (ed25519), the private key stored as the environment's secret by the worker, only the public key shown to paste on the server
- [x] SCRUM-138 *(1 h)* Bug: Connect refused after a `.env` edit (Compose reads `env_file` only at container creation) and the compose worker can't read the App key (host path, no mount). The 409 names the missing settings (`details.missing`), the worker mounts the key folder, docs say recreate, never restart

**Tests**
- [x] SCRUM-51 *(15 min)* Unit: every allowed transition plus every forbidden pair
- [x] SCRUM-53 *(30 min)* Integration: webhook with a valid signature, an invalid signature, a duplicate delivery and an out-of-order event; OIDC token valid, expired, wrong audience and wrong repository; dispatch timeout → retried → exhausted → Failed; reconcile → `run_not_found`; a second active deployment refused by the index (409)
- [x] SCRUM-52 *(15 min)* GitHub API mocked with `respx`, OIDC with a local JWKS; no real GitHub calls in CI

**Definition of done:** a push to TaskFlow registers a release with SHA and digest, dev deploys automatically, requesting staging dispatches `deploy.yml`, and both statuses show up live. A user with a fresh repository of their own connects it from the UI, merges the setup pull request, pushes once and sees a release registered and a first deployment succeed, without reading the TaskFlow docs.

---

### Sprint 3: Approval engine (Tue 8 Dec – Wed 9 Dec 2026, closed) → `v0.3.0` · Epic SCRUM-14
**Goal:** a production deployment **cannot** proceed without the required approval.

**Backend**
- [x] SCRUM-54 *(45 min)* Migration: `approval_decisions` (`UNIQUE (deployment_id, reviewer_id)`); workspace setting `block_self_approval`; environment policy validated by a Pydantic model (`requires_approval`, `min_approvals`, `approval_ttl_hours`, `require_comment`, `promote_from_environment_id`, `rollback_requires_approval`) and editable by Admins
- [x] SCRUM-55 *(2 h)* `approval_service`:
  - [x] preconditions: release has a digest, a **Succeeded deployment in the `promote_from` environment**, requester role
  - [x] request → Awaiting approval with `policy_snapshot`, `approval_expires_at` and `base_deployment_id`
  - [x] decide: reviewer role, request unexpired and **not stale**, one decision per reviewer, self-approval rule, required comment
  - [x] **one transaction:** record decision → (if `min_approvals` reached) transition to Queued → insert dispatch job
  - [x] rejection → Rejected, no dispatch
- [x] SCRUM-56 *(30 min)* Expiry sweep → Expired
- [x] SCRUM-57 *(45 min)* `Idempotency-Key` on `POST /deployments`; `POST /deployments/{id}/cancel` (Awaiting approval and Queued only)
- [x] SCRUM-58 *(30 min)* Audit events: requested, approved, rejected, cancelled, expired, dispatched, finished

**TaskFlow**
- [x] SCRUM-59 *(15 min)* GitHub `production` environment protection for `deploy.yml` (deployment-branch rule, required reviewers if the plan allows) as a second layer

**Frontend**
- [x] SCRUM-60 *(45 min)* "Request deployment" with a confirmation dialog for production, showing promotion evidence
- [x] SCRUM-61 *(1 h)* **Approvals inbox:** pending list, release evidence (commit, digest, promotion result), approve and reject with comment
- [x] SCRUM-62 *(30 min)* Environment policy form (Admin)
- [x] SCRUM-63 *(45 min)* Approver identity and time on deployment details; audit log view

**Tests**
- [x] SCRUM-64 *(30 min)* Developer cannot approve; Reviewer from another workspace gets 404; self-approval blocked when enabled
- [x] SCRUM-65 *(45 min)* Expired and stale requests refused; a second decision by the same reviewer refused; approving while another deployment is active returns 409; `min_approvals = 2` needs two reviewers
- [x] SCRUM-66 *(30 min)* Same `Idempotency-Key` returns the same deployment; cancel after dispatch returns 409

**Definition of done:** as a Developer, request production → blocked until a Reviewer approves → the workflow is dispatched and the full audit trail is visible.

---

### Sprint 4: Health and rollback (Wed 9 Dec – Fri 11 Dec 2026, closed) → `v0.4.0` · Epic SCRUM-15
**Goal:** a failed or unhealthy release can be replaced by an earlier known-good artifact.

**Worker**
- [x] SCRUM-67 *(1 h)* **SSRF guard** for health URLs (scheme allowlist, private-address block unless `HEALTH_CHECK_ALLOW_PRIVATE`, no redirects), checked on save and before every request
- [x] SCRUM-68 *(1 h)* Migration `health_checks` + scheduled checks via `environments.next_check_at`; write `health_checks` rows; update `health_status` and `consecutive_failures`
- [x] SCRUM-69 *(1 h)* Verification job: `verify_successes` passes within `verify_timeout_seconds` → **Succeeded**; `failure_threshold` consecutive failures or the timeout → **Unhealthy**
- [x] SCRUM-70 *(30 min)* Retention sweep (scheduled checks 14 days, `done` jobs 7 days)

**Backend**
- [x] SCRUM-71 *(1.5 h)* `rollback_service`: candidates (releases that **succeeded in this environment**, with a digest, not current), permission, eligibility, `rollback_requires_approval`, new deployment `operation_type=rollback` with `rollback_of_deployment_id` and `reason`, dispatched through the same `deploy.yml`; **never changes the original failed deployment**
- [x] SCRUM-72 *(15 min)* `POST /environments/{id}/health/check-now` (enqueue)
- [x] SCRUM-126 *(1 h)* Health URL **Test**, backend (added 2 Dec 2026; split 11 Dec 2026, the UI is SCRUM-139): `POST /environments/{id}/health/test` (Admin, 202) enqueues one check through the SSRF guard; the worker stores it as a `kind = 'test'` row (status code, time, error; no deployment) that never changes the environment's health or its audit trail; `GET /environments/{id}/health/test` (Viewer) returns the newest one. Failure paths: a private address → refused with the reason, timeout, redirect refused
- [x] SCRUM-139 *(1 h)* Health URL **Test**, UI (split from SCRUM-126): a Test button in the environment form and the connect wizard (SCRUM-121) showing the last test; the connection checklist (SCRUM-120) gains each environment's health URL and last test

**TaskFlow**
- [x] SCRUM-73 *(15 min)* A "bad" release that is ready to go: `/health` returns 503

**Frontend**
- [x] SCRUM-74 *(1 h)* Environment details: health badge, check history (table or sparkline), current release, **version comparison across environments**; keeps **deployment status** and **environment health** visually distinct
- [x] SCRUM-75 *(30 min)* Rollback dialog: current vs. target version, reason field, explicit confirmation
- [x] SCRUM-76 *(30 min)* Deployment details: health checks tab; links between failed and rollback deployments

**Tests**
- [x] SCRUM-77 *(1.25 h)* Threshold logic (a single transient failure doesn't flip state); verification timeout; SSRF-blocked URL; rollback to an ineligible target rejected; rollback workflow failure; concurrent rollback returns 409; retention keeps verification checks

**Tooling** (added 28 Nov 2026; deferred tool, `maintenance.md` §4)
- [x] SCRUM-112 *(30 min)* Turn on **graphify**: build the code graph (`graphify update .`, code pass only, `graphify-out/` git-ignored) and check the cross-module invariants: only `deployment_service` sets `status`; the API process never calls GitHub, the LLM or health URLs. A violation becomes a `Bug:` Task

**Definition of done:** deploy the bad release to production → it ends Unhealthy and the environment turns unhealthy → roll back to the earlier digest → health is restored. History shows both deployments.

---

### Sprint 5: AI assistant (Fri 11 Dec – Thu 17 Dec 2026, closed) → `v0.5.0` · Epic SCRUM-16
**Goal:** a failed deployment shows a useful AI explanation without controlling any operations.

**Backend and worker**
- [x] SCRUM-78 *(45 min)* `AIService` interface plus one provider adapter (configured through `AI_PROVIDER`, `AI_MODEL`)
- [x] SCRUM-79 *(1 h)* **Log sanitizer:** redact tokens, keys, passwords, connection strings, emails and private keys; cap the size; pick relevant excerpts (failed step and its surrounding lines)
- [x] SCRUM-80 *(30 min)* Fetch failed job logs through the GitHub API (installation token, worker only)
- [x] SCRUM-81 *(30 min)* Prompt that treats logs as **untrusted data** (delimited, with instructions not to follow embedded text)
- [x] SCRUM-82 *(30 min)* Pydantic schema for the structured response; reject and store "unavailable" on invalid output
- [x] SCRUM-83 *(30 min)* Migration: `ai_failure_reports` (`status`, `model_provider`, `model_id`, `analysis_version`, evidence)
- [x] SCRUM-84 *(1 h)* `analyze_deployment_failure`, `summarize_pipeline_logs`, `generate_release_notes`
- [x] SCRUM-85 *(30 min)* `compare_deployment_failures` (`p2`)
- [x] SCRUM-86 *(30 min)* Runs as `ai_analysis` / `ai_release_notes` jobs, auto-enqueued on Failed or Unhealthy; a deployment never waits on AI
- [x] SCRUM-87 *(15 min)* Authorization: users see analysis only for deployments in their workspace
- [x] SCRUM-141 *(1.5 h)* AI release notes: `ai_release_notes` table and job (split from SCRUM-89, which had no backend)
- [x] SCRUM-142 *(1 h)* AI release notes: `GET`/`POST /releases/{id}/release-notes` and API types (blocks SCRUM-89)

**Frontend**
- [x] SCRUM-88 *(1 h)* AI analysis panel on failed or unhealthy deployments: summary, category, severity, probable cause (labeled **"AI-generated hypothesis"**), evidence excerpts, recommendations
- [x] SCRUM-89 *(15 min)* "Generate release notes" on release details
- [x] SCRUM-90 *(30 min)* States for unavailable, in progress and retry
- [x] SCRUM-140 *(1 h)* Bug: the connection checklist looks stuck (a spinner on every to-do step) and offers no actions. Progress header, static icons, done items folded, per-item "How to do it" with role-gated Do it / Check / Guide; the connect wizard opens `?step=`

**Tests**
- [x] SCRUM-91 *(45 min)* Sanitizer unit tests (secrets never leave the system); schema validation for good and bad payloads
- [x] SCRUM-92 *(30 min)* Provider timeout → deployment flow unaffected; prompt-injection fixture text doesn't change the output schema

**Definition of done:** the unhealthy TaskFlow deployment from S4 shows a structured, sensible explanation. With AI disabled, everything else still works.

---

### Sprint 6: DevOps delivery and polish (started Thu 17 Dec 2026) → `v1.0.0` · Epic SCRUM-17
**Goal:** the platform is deployed, anyone can run their own instance from a clone with one command and a browser wizard, and the end-to-end demo can be repeated.

**DevOps**
- [x] SCRUM-93 *(45 min)* Multi-stage production Dockerfiles (backend, worker, frontend `output: standalone`), non-root users
- [x] SCRUM-94 *(45 min)* Production `docker-compose.yml`: proxy (Caddy, automatic TLS, `/` → frontend and `/api` → backend on **one origin**), frontend, backend, worker, db (named volume, not exposed publicly)
- [x] SCRUM-96 *(1 h)* `release.yml`: build → **Trivy (fail on HIGH/CRITICAL)** → push to GHCR → SSH deploy (`compose pull`, `alembic upgrade head`, `up -d`) → smoke test `/healthz`
- [x] SCRUM-97 *(45 min)* `infra/scripts/backup.sh` (nightly `pg_dump`, retention, off-host copy) and `restore.sh`. **Run one restore test.**
- [x] SCRUM-98 *(30 min)* Prometheus `/metrics` and a Grafana dashboard (`p2`)

**Self-hosting** (added 2 Dec 2026; nobody edits `.env` or registers the GitHub App by hand, and the worker starts with the stack)
- [x] SCRUM-127 *(30 min)* ADR-0009: instance settings (GitHub App credentials, AI key) stored **encrypted in Postgres** with one `SECRETS_ENCRYPTION_KEY` from the env; env values win when set; key rotation; the one-time setup token. Updates `security.md` (App credentials no longer only in the env file)
- [x] SCRUM-128 *(1.5 h)* Encrypted instance settings store: `instance_settings` (not a tenant table), AES-GCM with `SECRETS_ENCRYPTION_KEY`, read by the API and the worker, never returned by the API. Failure paths: a wrong or missing key with encrypted values stored stops startup with a clear error that prints no values
- [x] SCRUM-129 *(1.5 h)* First-run setup API: while no workspace exists, a **setup token** is generated, stored as SHA-256 and printed once to the backend log; `GET /setup/status`; `POST /setup` (token required, throttled like login) creates the workspace and the first Admin and uses the token up in the same transaction; afterwards every setup route answers 404. Failure paths: a wrong, reused or missing token → 403, a second setup → 404, nothing written
- [x] SCRUM-130 *(1.5 h)* GitHub App **manifest flow, API half**: Admin gets a manifest built from `SITE_ORIGIN` (webhook URL, setup URL, callback, permissions and events exactly as `security.md` allows, including ADR-0008's, OAuth during installation on) plus a single-use, session-bound state; the callback stores GitHub's `code` and queues the conversion job (the API never calls GitHub); `GET` shows the registration status. Failure paths: replayed or foreign state → 403, an App configured from env or the store → the flow is hidden and refused, no `SECRETS_ENCRYPTION_KEY` → refused
- [x] SCRUM-143 *(1.5 h)* Manifest **conversion job** (`POST /app-manifests/{code}/conversions`, worker) stores the App id, slug, client id and secret, webhook secret and private key encrypted; the API and worker use the stored credentials and reload them in process (no restart). Failure paths: expired code or failed conversion → registration `failed` with a reason, shown on the page; no key or an App configured meanwhile → failed before calling GitHub (split from SCRUM-130, 20 Dec)
- [x] SCRUM-131 *(1 h)* **Worker heartbeat** (every 15 s, its own task so a long job doesn't stall it) and GitHub reachability (app-JWT `GET /app` every 5 min) recorded in an instance-level table. Failure paths: GitHub 401 or timeout → unreachable with a reason code, no App → not configured, a heartbeat error never stops the worker
- [x] SCRUM-144 *(1 h)* `GET /system/status` (Admin): worker last seen, migrations at head, GitHub App configured (from env or the store) and reachable, last valid webhook delivery, AI on or off. Failure paths: no heartbeat for 60 s → worker shown as down, with the command to start it; non-Admin → 403 (split from SCRUM-131, 20 Dec)
- [x] SCRUM-132 *(1 h)* `setup.sh`: checks Docker and the Compose plugin, asks only for the domain (or `localhost`), writes `.env` from `.env.example` with random secrets (database password, `SECRETS_ENCRYPTION_KEY`), `chmod 600`, starts the stack and prints the setup URL and where the token is. Refuses to overwrite an existing `.env`. Blocked by SCRUM-94
- [x] SCRUM-133 *(1 h)* `/setup` page: setup token, workspace name, first Admin; then a "Create GitHub App" step (form post to GitHub with the manifest, for a personal account or an organization) with its status; empty, loading and error states
- [x] SCRUM-134 *(1 h)* Settings → System status page (Admin): the items from `GET /system/status`, each with what to do when it's red; on `localhost`, explains that GitHub can't reach the webhook and that the reconcile sweep keeps status moving
- [x] SCRUM-135 *(1 h)* Integration: setup token (valid, wrong, reused, after setup), manifest state (replay, other session), conversion failure, settings decrypt with a wrong key, heartbeat stale → down; GitHub mocked with `respx`
- [x] SCRUM-136 *(45 min)* `docs/SELF_HOSTING.md` (clone → `./setup.sh` → browser), README link, guide §14.6 (`SECRETS_ENCRYPTION_KEY`), `.env.example`
- [x] SCRUM-95 *(30 min)* Production GitHub App created on the VPS instance through the manifest flow (SCRUM-130, 133); the `chmod 600` env file keeps only what `setup.sh` writes

**Product polish**
- [x] SCRUM-99 *(1 h)* Dashboard: summary cards, env × app matrix, recent activity, pending approvals, failed deployments, dead jobs, success rate over a date range
- [x] SCRUM-100 *(30 min)* Deployment history filters (app, env, status, actor, date)
- [x] SCRUM-101 *(30 min)* Consistent status vocabulary and colors; empty, loading, error and permission-denied states everywhere
- [x] SCRUM-102 *(15 min)* UTC storage and local-time rendering checked

**Quality**
- [x] SCRUM-103 *(45 min)* Playwright E2E: login → request → approve → status updates → rollback UI
- [x] SCRUM-137 *(30 min)* Playwright E2E: connect repository wizard → setup pull request opened (GitHub mocked)
- [x] SCRUM-104 *(45 min)* Failure-path test sweep (GitHub timeout, lost webhook, duplicate webhook, rejected approval, unhealthy endpoint, rollback failure)
- [x] SCRUM-105 *(15 min)* Coverage report; Trivy report (secrets removed)

**Documentation and portfolio**
- [x] SCRUM-106 *(30 min)* README: architecture diagram, features, local setup, demo credentials (non-production)
- [x] SCRUM-107 *(15 min)* ER diagram, API docs link, TaskFlow workflow docs
- [x] SCRUM-145 *(45 min)* Bug: Settings → System shows the development worker command in production; return the command by `ENV`, with a regression test (found in SCRUM-136)
- [x] SCRUM-146 *(2 h)* Members API: list, change role, remove (guide §9); the last Admin can't be removed or demoted; audited
- [x] SCRUM-150 *(2 h)* Members API: one-time invite link (7 days, only its hash stored) and accepting it with a name and password; split from SCRUM-146
- [x] SCRUM-147 *(2 h)* Settings → Members page and the invite page on SCRUM-146 and SCRUM-150; replaces "One user for now" in `SELF_HOSTING.md`
- [x] SCRUM-151 *(1 h)* Bug: removing a member while they sign in or send a request returns 500; lock the membership at login, 401 for a deleted session, two-connection race tests (found in SCRUM-146)
- [x] SCRUM-152 *(1 h)* Bug: starting the GitHub App setup returns 500, or deadlocks with a removal, when the Admin's session is deleted during the request (`p2`, found in SCRUM-151)
- [x] SCRUM-153 *(1 h)* Bug: a login in progress can succeed with a password that an invite accept has just replaced (found in SCRUM-151)
- [x] SCRUM-154 *(1 h)* Bug: an approval still counts when its reviewer is removed or demoted while the request runs (`p2`, found in SCRUM-151)
- [x] SCRUM-155 *(2 h)* Bug: a member removed or demoted while their request runs can still complete a deployment, rollback, environment policy or workspace change (`p2`, found in SCRUM-154)
- [x] SCRUM-156 *(1 h)* Bug: the GitHub App setup callback can deadlock when the Admin's session is deleted during the request (`p2`, found in SCRUM-152)
- [x] SCRUM-157 *(2 h)* Bug: a member removed or demoted while their request runs can still register a release, open a setup pull request or change an integration or application (`p2`, found in SCRUM-155)
- [x] SCRUM-158 *(1 h)* Bug: Create GitHub App fails on a localhost install because GitHub refuses the localhost webhook URL (`p1`, found in SCRUM-149)
- [x] SCRUM-159 *(30 min)* Bug: `restore.sh` sometimes fails because it doesn't wait for the scratch database's final start (`p2`, found in SCRUM-149)
- [ ] SCRUM-160 *(30 min)* Bug: the database healthcheck can pass before the final Postgres start on a first install (`p2`, found in SCRUM-159)
- [x] SCRUM-148 *(45 min)* Run the README local setup from a fresh clone (not run in SCRUM-106); fix the outdated `GITHUB_API_URL` comment in `.env.example`
- [x] SCRUM-149 *(2 h)* Run `SELF_HOSTING.md` end to end to a green status page: setup-token command, GitHub App, real domain, Operate commands (partly verified in SCRUM-136)
- [ ] SCRUM-108 *(45 min)* Screenshots and a 3–5 minute walkthrough video (approvals, failure, AI, rollback)
- [ ] SCRUM-109 *(30 min)* Rehearse the [demo script](DEVELOPMENT_LIFECYCLE.md#172-demo-script--10-minutes) twice on the live instance

**Definition of done:** all [MVP acceptance criteria](#7-mvp-acceptance-checklist) are checked, and the live instance runs the full demo. On a fresh server, `git clone` + `./setup.sh` + the browser wizard give a running instance with an Admin, a GitHub App and a green status page, with no hand-edited `.env` values beyond the domain.

---

## 5. Work tracking

### Board
Jira project **`SCRUM`** is the only work tracker (one board sprint plus one Epic per sprint, one Task per checklist item, everything assigned to the owner; see [`.claude/rules/jira-workflow.md`](../.claude/rules/jira-workflow.md)). Board columns: **To Do → In Progress → Done** (no In Review column: a Task stays *In Progress* until its PR is merged). GitHub is used for code, PRs and Actions runs only. A ticket moves to *In Progress* only when it meets the [Definition of Ready](JIRA_PLANNING.md#definition-of-ready), and to *Done* only when it meets the [Definition of Done](DEVELOPMENT_LIFECYCLE.md#144-definition-of-done-dod).

### How the work flows
1. **All sprints are planned once, up front.** Every sprint's Epic, its Tasks (one per checkbox below) and its board sprint are created in Jira in a single approved pass. Each key is written next to its checkbox.
2. **Sprints run one at a time.** Only the current board sprint is active; the rest wait in the *future* state.
3. **Every day, Claude plans the day.** In the first session of each new date, Claude picks the next unblocked Tasks of the active sprint in dependency order (no hour target), labels them `today` in Jira (JQL `project = SCRUM AND labels = today`) and rewrites the "Today" block below.
4. **Each Task starts in plan mode.** The developer opens a Task in plan mode; Claude writes the plan, and the Task moves to *In Progress* once the plan is approved.
5. **Git per Task:** one branch and one PR per Task, branched from `main` (never stacked on another Task branch). When the developer asks to complete several Tasks in bulk, they share one branch and one PR that lists every key. Claude commits after each working step, reviews before the first push, and opens the PR once the Task is done; the developer rebase-merges by hand (Claude never merges). Full steps in [`git-workflow.md`](../.claude/rules/git-workflow.md#task-lifecycle).
6. **Done is automatic.** Claude ticks the Task's checkbox inside its own PR (`main` is protected), then moves the Task to *Done* as soon as it passes `/dod-check` and the PR is merged. When the sprint's last Task is Done, Claude closes the Epic and the board sprint, starts the next sprint, records both real dates in [§3](#3-sprint-dates), and drafts the retro.

### Today
<!-- Claude rewrites this block in the first session of each day (jira-workflow.md §1), keys only, no prose. -->
- **Date:** Thu 31 Dec 2026 (Sprint 6 started Thu 17 Dec)
- **Today's Tasks:** SCRUM-158 · SCRUM-159 · SCRUM-148 · SCRUM-149
- **Done today:** SCRUM-158 · SCRUM-159 · SCRUM-148 · SCRUM-149
- **Carried over:** none
- **Blocked:** none
- **Next:** SCRUM-160 · SCRUM-108 · SCRUM-109

### Labels
| Group | Labels |
|---|---|
| Area | `area:api` `area:web` `area:worker` `area:db` `area:github` `area:ai` `area:infra` `area:docs` |
| Type | `type:feature` `type:bug` `type:chore` `type:test` `type:spike` |
| Sprint | `sprint:0` … `sprint:6` |
| Priority | `p0` (MVP-critical) · `p1` (MVP) · `p2` (nice to have, done last in its sprint) |

### Solo cadence
| When | What | Time |
|---|---|---|
| Once, before Sprint 1 | Up-front planning: review and approve every sprint's Tasks, then Claude creates them in Jira | 1–2 h |
| First session of each day | Claude picks the next unblocked Tasks (`today` label, dependency order) and updates the "Today" block; you confirm or swap | 5 min |
| Per Task or bulk run | Start it in plan mode, approve the plan, build; Claude marks it Done when `/dod-check` passes and the PR is merged | its size |
| Sprint end (when its last Task is Done) | Claude closes the sprint, starts the next at once and records both real dates; you demo to yourself (record it), tag `v0.N.0`, review the retro draft | 15 min |

---

## 6. Risks and non-negotiables

### Top delivery risks
| Risk | Early signal | Response |
|---|---|---|
| GitHub App and webhook setup is harder than expected | No release registered after the GitHub Tasks of S2 merge | Release registration (OIDC) doesn't depend on webhooks; until webhooks work, the reconcile sweep reads run status from the API |
| S2 is the heaviest sprint (worker, GitHub App, OIDC, webhooks, state machine, repository picker, connect repository) | No run dispatched once the dispatch Tasks merge | Keep the dispatch → webhook → timeline path working first; the connect-repository Tasks build on it |
| Deploy target for TaskFlow is unclear | SCRUM-39 open questions | Use the same VPS with separate compose projects per environment (`taskflow-dev/staging/prod`) |
| A Task turns out much bigger than its size | It needs more than one PR | Split it into new Tasks in the same sprint (`jira-workflow.md` §3) instead of growing the PR; never thin out approval-engine work |
| Setup pull requests need broader GitHub App permissions | ADR-0008 (accepted) | Pull request only, never a push to the default branch, no Administration; deploy keys stay manual (no Secrets write) |
| AI output quality is poor | First real analyses in S5 | Narrow the input to the failed step's excerpt; add few-shot examples; keep the schema strict |
| VPS and TLS problems | First deploy in S6 | Fall back to the provider's default domain; Caddy handles certificates |

### Non-negotiables
There is no cut list: every Task is finished. These are never weakened to make a Task smaller: real GitHub Actions integration, digest-based deployment, backend RBAC and workspace isolation, the approval gate, the single-active-deployment constraint, health verification, manual rollback, the audit trail, webhook signature validation, OIDC release verification, the reconcile and expiry sweeps, the SSRF guard, backups, pull-request-only writes to a user's repository, and encrypted instance secrets.

---

## 7. MVP acceptance checklist

- [ ] **Application setup:** an admin can connect a GitHub repository and configure three environments.
- [ ] **Release registration:** a successful CI workflow creates a release record with commit SHA and image digest.
- [ ] **Staging:** a release can be deployed to staging through GitHub Actions, and its status appears in ReleaseGuard.
- [ ] **Production gate:** a developer cannot trigger production deployment until the required approval is recorded.
- [ ] **Auditability:** the system records who requested, approved, rejected and executed each deployment.
- [ ] **Health:** the system records HTTP health checks and marks the environment unhealthy after the failure threshold.
- [ ] **Rollback:** an authorized user can select an earlier successful artifact and trigger a new rollback deployment.
- [ ] **AI:** a failure detail page shows a structured explanation based on sanitized failure evidence.
- [ ] **Security:** workspace data is isolated, role checks run in the backend, and webhook signatures are validated.
- [ ] **Delivery:** ReleaseGuard runs through Docker Compose on a reachable environment, with a documented setup and backup procedure.
- [ ] **Connect repository:** a user connects their own repository from the UI, merges the setup pull request and reaches a first successful deployment, with each health URL tested from the UI.
- [ ] **Self-hosting:** on a fresh server, `git clone` + `./setup.sh` + the browser wizard give a running instance with an Admin, a GitHub App and a green status page.

| Criterion | Delivered in |
|---|---|
| Application setup | S1 (+ GitHub connect in S2) |
| Release registration, Staging | S2 |
| Production gate, Auditability | S3 |
| Health, Rollback | S4 |
| AI | S5 |
| Security | S1–S3 (verified in S6) |
| Delivery | S6 |
| Connect repository | S2 (+ health URL Test in S4) |
| Self-hosting | S6 |
