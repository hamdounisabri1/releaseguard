# ReleaseGuard: Development Lifecycle Guide

> **Deployment Approval & Rollback Manager**
> Next.js · FastAPI · PostgreSQL · Docker · GitHub Actions · AI-assisted failure analysis

| Item | Value |
|---|---|
| Source specification | [ReleaseGuard_Project_Specification.pdf](ReleaseGuard_Project_Specification.pdf) (v1.0, 22 Nov 2026) |
| Execution plan | [PROJECT_PLAN.md](PROJECT_PLAN.md) |
| Audience | Anyone building, reviewing or demoing ReleaseGuard |
| Status | Living document. Update it whenever architecture, process or scope changes |

This guide brings together everything the team needs to understand **what** ReleaseGuard is, **how** it is built, and **how we work** while building it. Sections 1–13 and 15–19 summarize and expand on the specification. Section 14 sets out the engineering process that the spec does not cover. Where this guide recommends something that is not in the spec, the text marks it as *(recommendation)*.

> **Design revision, 23 Nov 2026.** The architecture was reviewed before any code was written ([ARCHITECTURE_REVIEW.md](ARCHITECTURE_REVIEW.md)) and the decisions are recorded in [ADRs 0001–0007](adr/). This guide reflects the revised design. In short: a DB-enforced single active deployment per environment, a state machine without stuck states, approvals and rollbacks stored on the deployment, one Postgres jobs table for all async work, one `deploy.yml` workflow, release registration through GitHub OIDC, and CSRF/SSRF defenses.

---

## Table of contents

1. [Project overview](#1-project-overview)
2. [Core domain concepts](#2-core-domain-concepts)
3. [Users, roles and permissions](#3-users-roles-and-permissions)
4. [Feature catalogue](#4-feature-catalogue)
5. [System architecture](#5-system-architecture)
6. [Technology stack](#6-technology-stack)
7. [Data model](#7-data-model)
8. [Deployment state machine](#8-deployment-state-machine)
9. [REST API surface](#9-rest-api-surface)
10. [GitHub Actions integration](#10-github-actions-integration)
11. [Rollback design](#11-rollback-design)
12. [AI deployment assistant](#12-ai-deployment-assistant)
13. [Security, reliability and auditability](#13-security-reliability-and-auditability)
14. [Development lifecycle process](#14-development-lifecycle-process)
15. [Frontend screens and UI principles](#15-frontend-screens-and-ui-principles)
16. [Roadmap summary](#16-roadmap-summary)
17. [MVP acceptance criteria and demo script](#17-mvp-acceptance-criteria-and-demo-script)
18. [Risks and mitigations](#18-risks-and-mitigations)
19. [References](#19-references)

---

## 1. Project overview

### 1.1 The problem
Small teams often track what is running in production through a mix of separate tools, chat messages and manual notes. They know a pipeline passed. They often **don't** know:

- which exact image is deployed in each environment,
- who approved it,
- whether the application is actually healthy, and
- how to get back to the last known-good release.

### 1.2 What ReleaseGuard is
ReleaseGuard is a **release-control and visibility layer** for small teams. It brings releases, environment versions, production approvals, deployment history, health checks and controlled rollback together in one auditable interface.

> **Positioning: ReleaseGuard is *not* a CI/CD engine.**
> GitHub Actions still builds, tests and deploys. ReleaseGuard **decides** whether a release may proceed, **records** every decision, **triggers** approved workflows, **monitors** the outcome and **coordinates** rollback. The backend never runs deployment shell commands on a user's behalf.

### 1.3 Primary objectives
1. Know exactly which release is running in each environment.
2. Block production deployment until the approval policy is satisfied.
3. Keep a searchable, durable history of deployments and approvals.
4. Detect application health problems after deployment, not only CI/CD job failures.
5. Restore a known-good release through a controlled rollback workflow.
6. Use AI to explain failures **without** giving AI any operational authority.

**Success means** a reviewer can open the platform, find the production version, see how it was approved, inspect the deployment result, and understand how to recover if it becomes unhealthy.

### 1.4 Reference scenario: TaskFlow
The demo uses a small sample application, **TaskFlow**, that publishes Docker images and is promoted through three environments:

| Environment | Running version | Policy |
|---|---|---|
| Development | v1.8.4 | Automatic deployment after successful CI |
| Staging | v1.8.4 | Automatic or manually requested |
| Production | v1.8.2 | Protected; approval required |

**Happy path:**
1. A developer pushes a change to TaskFlow.
2. GitHub Actions runs lint, tests and security checks, then builds and publishes a Docker image.
3. `ci.yml` registers the release with ReleaseGuard (authenticated by a GitHub OIDC token): version, commit SHA, image tag and **immutable digest**. Development deploys automatically.
4. ReleaseGuard dispatches `deploy.yml` to staging (automatically or on request) and tracks the run.
5. A developer requests production deployment. ReleaseGuard checks the policy (staging succeeded) and the deployment waits in *Awaiting approval*.
6. An authorized reviewer approves or rejects it. The decision and comment are recorded.
7. After approval, the deployment is *Queued* and the worker dispatches `deploy.yml` for production.
8. The workflow deploys the approved image. Once it finishes, the environment points to the new version and ReleaseGuard verifies it with HTTP health checks.
9. If verification passes, the deployment is **Succeeded**. If it fails, the deployment is marked **Unhealthy** and a manual rollback can start.

---

## 2. Core domain concepts

> **Release ≠ Deployment.**
> A **release** is an immutable version of the application. A **deployment** is one *attempt* to install a release into one environment. Deploying v1.8.5 to staging on Monday and to production on Tuesday creates **two deployment records** that point to **one release**.

### Glossary

| Term | Meaning |
|---|---|
| **Release** | An immutable version of an application, identified by its source revision and build artifact. |
| **Deployment** | An attempt to install a release into a specific environment. |
| **Environment** | A named deployment target: development, staging or production. |
| **Artifact** | The packaged output of a build, here a Docker image. |
| **Image digest** | A content-addressed identifier (`sha256:…`) for one specific container image. This is the authoritative artifact identity. |
| **Workflow dispatch** | A GitHub API event that starts a workflow manually with defined inputs. |
| **Webhook** | An HTTP event that GitHub sends to notify ReleaseGuard about activity. |
| **Health check** | An HTTP request that checks whether the deployed app responds as expected. |
| **Verification** | The health checks run right after a deploy; they decide Succeeded or Unhealthy. |
| **Environment policy** | Per-environment rules: auto-deploy, approval, promotion source, rollback approval. |
| **Active deployment** | A deployment in Queued, Deploying or Verifying. At most **one** per environment. |
| **Job** | A row in the `jobs` table that the worker runs (dispatch, health check, AI, sweeps). |
| **Rollback** | A **new** deployment that restores a previously published artifact. |
| **RBAC** | Role-based access control: permissions are assigned by workspace role. |
| **Audit log** | A durable record of significant user and system actions. |
| **Workspace** | The tenancy boundary. All data is scoped to a workspace. |

---

## 3. Users, roles and permissions

Version 1 has **one workspace with multiple members**. The workspace boundary makes authorization explicit and leaves a clean path to multi-team support later.

### 3.1 Permission matrix

| Capability | Admin | Developer | Reviewer | Viewer |
|---|:-:|:-:|:-:|:-:|
| View dashboard, environments, releases, deployments, audit log | ✅ | ✅ | ✅ | ✅ |
| Manage workspace, members and roles | ✅ | | | |
| Connect and disconnect the GitHub integration | ✅ | | | |
| Create, edit and archive applications | ✅ | ✅ (permitted apps) | | |
| Configure environments, health checks and approval policy | ✅ | | | |
| Register releases (manually or via CI callback) | ✅ | ✅ | | |
| Request staging or production deployment | ✅ | ✅ | | |
| Approve or reject production requests | ✅ | | ✅ | |
| Initiate rollback | ✅ | ✅ (if permitted) | | |
| Request AI analysis | ✅ | ✅ | ✅ | ❌ (a Viewer reads the report, `GET`, but can't enqueue a job) |
| Request AI release notes | ✅ | ✅ | ❌ | ❌ (same capability as registering releases; any role reads the draft, `GET`) |

### 3.2 Authorization rules
- **Enforce permissions in the backend** (FastAPI dependencies and the service layer). Hiding a button in the frontend is **not** authorization.
- Every query is **scoped to the current workspace**. The API must never return another workspace's data.
- A reviewer must hold the Reviewer or Admin role in the target workspace.
- **Self-approval** of production deployments can be blocked by a workspace policy setting.
- Every important action is recorded with **actor, timestamp, target object, action and result**.

---

## 4. Feature catalogue

Each module is listed with its MVP status and the sprint that delivers it (see [PROJECT_PLAN.md](PROJECT_PLAN.md)).

| # | Module | MVP? | Sprint |
|---|---|:-:|:-:|
| 4.1 | Dashboard and overview | ✅ | S1 shell → S6 metrics |
| 4.2 | Application management | ✅ | S1 |
| 4.3 | Release and version management | ✅ | S2 |
| 4.4 | Environment management | ✅ | S1 (CRUD), S4 (health config) |
| 4.5 | Production approval system | ✅ | S3 |
| 4.6 | Deployment history and details | ✅ | S2 |
| 4.7 | Health monitoring | ✅ | S4 |
| 4.8 | Controlled rollback (manual) | ✅ | S4 |
| 4.9 | AI deployment assistant | ✅ (basic) | S5 |

### 4.1 Dashboard and overview
Answers three questions: *What is deployed? What needs attention? What happened recently?*
- Summary cards: registered applications, successful deployments, failed deployments, pending approvals, unhealthy environments.
- Environment overview: application × environment, with current version and health status.
- Timeline of recent deployment activity (status, version, initiator, environment).
- Pending approvals panel with a direct link to each request.
- Failed deployments panel linking to logs, the workflow run and the AI analysis.
- Deployment success rate over a selectable date range, labeled as an operational metric.
- As built (SCRUM-99): the range (30 days by default) applies to the succeeded, failed and unhealthy counts, the success rate and the failures panel; every other number is the current state. Success rate = succeeded / (succeeded + failed + unhealthy), "no data" when there is none. The page also lists **dead jobs** (kind, error class, attempts, never the payload), and each card links to the list behind its number. The failures panel links to the deployment (which shows the AI analysis) and to the workflow run.

### 4.2 Application management
- Create, edit, archive and view applications. **GitHub repositories only in v1.**
- Stored fields: name, description, repository owner and name, repository URL, default branch, workflow names.
- Repository connection through a **GitHub App installation**.
- Each app gets development, staging and production environments.
- Health-check URL and expected-response policy per environment.

> Keep the integration narrow: no GitLab, Bitbucket or other CI providers in v1. One complete GitHub integration is worth more than several partial ones.

### 4.3 Release and version management
A release records exactly what was built and what should be deployed:
- version (SemVer or Git tag), commit SHA, branch
- Docker image repository, tag and **digest**
- source (`ci` through GitHub OIDC, or `manual`), build timestamp and the actor who started it
- GitHub workflow run ID and URL, plus commit and PR links where available
- release notes or a generated commit summary
- links to every deployment of this release

**The image digest is the authoritative artifact ID** ([ADR-0002](adr/0002-deploy-by-image-digest.md)). Tags are labels and can change. Every deployment is by digest.

**Registration** comes from TaskFlow's `ci.yml` with a GitHub Actions **OIDC** token ([ADR-0006](adr/0006-release-registration-via-oidc.md)). The backend verifies the token and binds it to the application's repository and CI workflow. Manual registration is an Admin/Developer fallback.

### 4.4 Environment management
| Environment | Default policy | Purpose |
|---|---|---|
| Development | `auto_deploy_on_release` | Early integration and developer feedback |
| Staging | Auto or on request; `promote_from` = development | Validate the release in a production-like environment |
| Production | `requires_approval`; `promote_from` = staging | Protected environment used by real users |

Capabilities: show the **current release** (`environments.current_deployment_id`) and the environment's **health**, compare versions across environments (to make promotion gaps visible), show per-environment history, configure health-check URL, interval, timeout, failure threshold and verification rule, and edit the environment policy:

| Policy field | Meaning |
|---|---|
| `auto_deploy_on_release` | Create and dispatch a deployment as soon as a release is registered |
| `requires_approval`, `min_approvals` | Reviewer gate and how many approvals are needed (default 1) |
| `approval_ttl_hours`, `require_comment` | Request expiry and whether decisions need a comment |
| `promote_from_environment_id` | The release must have a **Succeeded** deployment there first |
| `rollback_requires_approval` | Whether rollbacks go through the gate too (default off: incidents need speed) |

**At most one deployment per environment can be executing** (Queued, Deploying or Verifying). The database enforces it ([ADR-0003](adr/0003-deployment-aggregate.md)).

### 4.5 Production approval system *(core differentiator)*
- Request a deployment of a specific release to an environment whose policy requires approval.
- Check preconditions: the release has a digest, it has a **Succeeded** deployment in the `promote_from` environment, and the requester has the role.
- Freeze the policy on the deployment (`policy_snapshot`), so later policy edits don't change open requests.
- Show pending requests with requester, release, commit, digest, promotion evidence, environment and request time.
- Reviewers approve or reject, with an optional or required comment. Record identity, decision, comment and timestamp.
- Block unauthorized approval, a second decision by the same reviewer, and **stale or expired** requests. *Stale* means the environment's current deployment changed after the request was made.
- Optional: block self-approval (workspace setting) and require `min_approvals` reviewers.

**Flow:** request v1.8.5 → preconditions → *Awaiting approval* → the reviewer decides → **approved:** record the decision, move to *Queued* and enqueue the dispatch job **in one transaction**; the worker dispatches · **rejected:** no dispatch, the decision stays in the history.

### 4.6 Deployment history and details
Every attempt gets a durable record, whether it succeeds, fails or is cancelled, and even when a rollback follows.
- Search and filter by application, environment, version, status, actor and date range.
- Show duration, initiator, approver, commit, image digest and workflow run.
- Chronological timeline of state-change events.
- Links to GitHub Actions run logs and commits.
- A normalized error summary and selected log excerpts (sanitized).
- **Rollbacks are separate records. Never rewrite the original failure.**

### 4.7 Health monitoring
A green CI job does not prove the application is healthy. ReleaseGuard runs a **small, predictable set of HTTP checks** after each deployment and on a schedule.
- Per-environment endpoint (for example `/health`), expected status code, timeout, interval and consecutive-failure threshold.
- **Verification** (right after a deploy): `verify_successes` consecutive passes (default 3) within `verify_timeout_seconds` (default 300) → **Succeeded**; `failure_threshold` consecutive failures, or the timeout → **Unhealthy**. Each `deployment.verify` job is one check (probe through the SSRF guard with no transaction open, then the row and the decision under the deployment's and the environment's row locks); the first job fixes the deadline (`verify_timeout_seconds` after the deployment entered Verifying, so a late job doesn't stretch the window) and each follow-up carries it and runs 10 s later. A `blocked` result counts as a failure. If the `health_url` changed while a probe ran, that result is dropped and only the next check is queued. Unhealthy also sets the environment's `health_status` to `unhealthy` and its failure count (Succeeded sets `healthy`). An environment without a `health_url` is Succeeded at once on the first job (`{"verification": "no_health_url"}`); a URL cleared mid-verification ends Unhealthy (`health_url_removed`). A verify job that dies after its retries ends Unhealthy (`verification_error`). Each deployment's events record the reason (`failure_threshold`, `verify_timeout`).
- **Scheduled checks** (always): update `environments.health_status`. The environment turns **unhealthy** only after `failure_threshold` consecutive failures, so one transient failure changes nothing. The worker's `health_checks_due` sweep (every 5 s) claims environments with a URL and a due `next_check_at` (active applications only), moves `next_check_at` one `check_interval_seconds` on and enqueues one `health.check` job each, unless that environment's previous one is still pending or running (`max_attempts` 1: the next interval is the retry). The job reads, probes through the SSRF guard with no transaction open, then records the row and updates the environment under its row lock; a result for a URL that changed in the meantime is dropped. A guard refusal (`blocked`) counts as a failure. A change of `health_status` is audited as `environment.health_changed` (`{"from", "to"}`, system actor).
- Each check records timestamp, kind (`verification`, `scheduled` or `test`), outcome, HTTP code and response time, and links to the environment's current deployment. A `test` row (an Admin's "Test" of the health URL, SCRUM-126) has no deployment and never changes the environment's health.
- **SSRF guard:** only `http`/`https`, no redirects, and the resolved address must not be private, loopback or link-local (unless `HEALTH_CHECK_ALLOW_PRIVATE=true` in local dev). The URL is checked when saved and again before each request.
- **Retention:** scheduled checks are kept for 14 days; verification checks are kept forever.
- The UI shows current status and recent check history.

> v1 uses HTTP endpoint checks only. No tracing, log aggregation or metrics storage. Prometheus and Grafana are optional extensions.

### 4.8 Controlled rollback
Rollback **restores a known-good artifact**. It is a new deployment (`operation_type = rollback`) linked to the deployment it replaces, and it runs through the **same `deploy.yml` path** as every other deployment. The failed deployment is never deleted or changed. v1 supports **manual rollback only**. See [section 11](#11-rollback-design).

### 4.9 AI deployment assistant
AI reduces the time needed to understand a failure. It is **not** a general chatbot and **not** an operator.

| Capability | Input | Output |
|---|---|---|
| Failure explanation | Failed job or stage, sanitized logs, exit code, deployment metadata | Summary, probable cause, evidence, suggestions |
| Deployment summary | Events, statuses, durations, health results | A readable account of what happened |
| Release notes | Commit messages, PR descriptions | A readable change summary |
| Historical failure analysis | Failure records the user is authorized to see | Similar past failures and recurring patterns |

Example questions: *"What caused the last production deployment failure?"*, *"Have we seen this error before?"*, *"Which deployments failed in the last seven days?"*, *"What changed between v1.8.2 and v1.8.5?"* See [section 12](#12-ai-deployment-assistant).

---

## 5. System architecture

### 5.1 Style: modular monolith
The system has one Next.js app, one FastAPI backend, one PostgreSQL database and one small background worker ([ADR-0001](adr/0001-modular-monolith.md)).
- Business rules live in one backend codebase and can be tested together.
- The data is relational and transactional, which suits approvals and state changes.
- **The API never makes outbound network calls.** It writes state and jobs in one transaction and returns. The worker does all GitHub, health-check and AI I/O. No transaction is ever held open across a network call.
- The system can be split later if a real scaling or ownership need appears.

### 5.2 Component diagram

```mermaid
flowchart TB
    user([Team member / browser])
    proxy[Caddy · TLS<br/>one origin: / and /api]
    fe[Next.js frontend<br/>Dashboard · releases · approvals · history]
    be[FastAPI API<br/>REST · policies · state machine · webhook and OIDC intake]
    db[(PostgreSQL<br/>state · jobs · audit)]
    worker[Worker<br/>job loop · sweeps · dispatch · health · AI]
    gh[GitHub Actions<br/>ci.yml · deploy.yml]
    ghcr[(GitHub Container Registry)]
    ai[LLM provider<br/>behind AIService]
    target[TaskFlow sample app<br/>dev · staging · prod]

    user -->|HTTPS| proxy
    proxy --> fe
    proxy -->|/api| be
    be -->|SQLAlchemy| db
    worker -->|SQLAlchemy| db
    worker -->|workflow_dispatch · runs · logs| gh
    gh -->|workflow_run webhook · OIDC release callback| proxy
    gh -->|push image| ghcr
    gh -->|deploy by digest| target
    worker -->|HTTP health checks| target
    worker -->|sanitized evidence| ai
```

### 5.3 Component responsibilities

| Component | Responsibility |
|---|---|
| **Caddy** | TLS, and one origin for the browser: `/` → frontend, `/api` → backend (no CORS in production). |
| **Next.js frontend** | Dashboard, application configuration, release views, approvals, deployment details and rollback flows. |
| **FastAPI API** | REST API, validation, sessions, authorization, policies, state transitions, webhook and OIDC intake. Writes jobs; never calls out. |
| **PostgreSQL** | Source of truth: users, workspaces, applications, environments, releases, deployments, decisions, health checks, **jobs** and the append-only audit trail. |
| **SQLAlchemy + Alembic** | ORM mapping, queries and versioned schema migrations. |
| **Worker** | Claims jobs (`FOR UPDATE SKIP LOCKED`): workflow dispatch, verification and scheduled health checks, AI analysis; runs the periodic sweeps (approval expiry, run reconciliation, retention). |
| **GitHub Actions** | `ci.yml`: build, test, scan, publish, register the release. `deploy.yml`: deploy one digest to one environment. |
| **Container registry (GHCR)** | Versioned Docker artifacts. Deploy by digest. |
| **AI provider** | Structured failure explanations and release summaries, reached only through the isolated `AIService`. |

### 5.4 Backend services and how they relate

```mermaid
flowchart TB
    subgraph API process
        rel[release_service]
        appr[approval_service]
        rb[rollback_service]
        wh[webhook_service]
        dep[deployment_service<br/>transition · ALLOWED_TRANSITIONS]
        audit[audit]
    end
    subgraph Worker process
        jobs[job runner]
        disp[dispatch job]
        rec[reconcile sweep]
        exp[expiry sweep]
        hc[health_service]
        ai[ai_service]
        ghs[github_service]
    end
    rel --> dep
    appr --> dep
    rb --> dep
    wh --> dep
    exp --> dep
    rec --> dep
    hc --> dep
    dep --> audit
    appr --> audit
    rb --> audit
    rel --> audit
    dep -. enqueue dispatch .-> jobs
    jobs --> disp --> ghs
    rec --> ghs
    jobs --> ai --> ghs
```

| Service | Called by | Calls | Owns (writes) | Transaction |
|---|---|---|---|---|
| `deployment_service` | all services below | `audit`, job enqueue | `deployments.status`, `deployment_events`, `environments.current_deployment_id` | Inside the caller's transaction |
| `release_service` | `POST /releases`, `POST /releases/ci` | `deployment_service` (auto-deploy) | `releases` | One per request |
| `approval_service` | `POST /deployments`, `POST /deployments/{id}/decisions` | `deployment_service` | `approval_decisions` | Decision + transition + dispatch job together |
| `rollback_service` | `POST /rollbacks` | `deployment_service` | the new rollback deployment | One per request |
| `webhook_service` | `POST /github/webhooks` | `deployment_service` | `webhook_deliveries` | One per delivery |
| `health_service` | worker | `deployment_service` (verification outcome) | `health_checks`, `environments.health_*` | One per check, after the HTTP call |
| `github_service` | worker jobs only | GitHub REST | installation-token cache | **No transaction open** during HTTP |
| `ai_service` | worker jobs only | LLM provider, `github_service` (logs) | `ai_failure_reports` | Writes after the call |
| `audit` | every state-changing service | none | `audit_logs` (append-only) | Caller's transaction |

### 5.5 Layering rules (backend)
```text
HTTP route  →  service  →  repository / query function  →  database
  (thin)      (business      (data access only)
              rules, state
              transitions,
              permissions)
```
- **Routes are thin:** parse and validate input with Pydantic, call a service, return a response schema.
- **Services own the rules:** permission checks, state transitions, transactions and integration calls.
- **Repositories own data access:** no business logic.
- Only `deployment_service` changes deployment status (see [section 8](#8-deployment-state-machine)).
- Routes and services in the API process never call GitHub, the LLM or health URLs. They enqueue a job.

### 5.6 Repository layout

```text
releaseguard/
├── frontend/                 # Next.js (App Router, TypeScript)
│   ├── app/
│   │   ├── login/
│   │   ├── dashboard/
│   │   ├── applications/[appId]/
│   │   ├── deployments/[deploymentId]/
│   │   ├── approvals/
│   │   ├── audit/
│   │   └── settings/
│   ├── components/           # dashboard/, deployments/, approvals/, applications/, ui/
│   ├── hooks/
│   ├── services/             # API client calls
│   ├── types/                # shared domain types
│   └── lib/
├── backend/                  # FastAPI
│   ├── app/
│   │   ├── main.py
│   │   ├── core/             # config.py, security.py, permissions.py
│   │   ├── api/v1/           # applications, environments, releases, deployments,
│   │   │                     # approvals, rollbacks, health, github (routers)
│   │   ├── models/           # SQLAlchemy models
│   │   ├── schemas/          # Pydantic request/response models (incl. job payloads, policy)
│   │   ├── services/         # deployment, release, approval, rollback, webhook,
│   │   │                     # health, github, ai, audit
│   │   ├── repositories/
│   │   └── worker/           # job runner, job handlers, sweeps
│   ├── migrations/           # Alembic
│   ├── tests/
│   ├── Dockerfile
│   ├── pyproject.toml        # dependencies (uv)
│   └── uv.lock
├── worker/                   # worker entrypoint / Dockerfile (shares backend code)
├── infra/
│   ├── docker-compose.yml
│   ├── reverse-proxy/
│   └── scripts/              # backup, restore, deploy
├── .github/workflows/        # CI/CD for ReleaseGuard itself
├── docs/                     # this guide, project plan, ADRs, diagrams
└── README.md
```

The TaskFlow sample app lives in a **separate repository**, [hamdounisabri1/taskflow](https://github.com/hamdounisabri1/taskflow), with two workflows, `ci.yml` and `deploy.yml` (see [section 10](#10-github-actions-integration)).

---

## 6. Technology stack

### 6.1 Core stack (from the specification)

| Layer | Technology | Why it fits | Docs |
|---|---|---|---|
| Frontend | **Next.js + TypeScript** (App Router) | Component UI, file-system routing, strong typing | [nextjs.org/docs/app](https://nextjs.org/docs/app) |
| UI system | **Tailwind CSS + shadcn/ui** | Consistent dashboard components, quick to assemble | [ui.shadcn.com](https://ui.shadcn.com) |
| Backend | **Python + FastAPI** | Typed request and response APIs, OpenAPI docs, modular routers | [fastapi.tiangolo.com](https://fastapi.tiangolo.com/tutorial/bigger-applications/) |
| Validation | **Pydantic** | Validates API payloads **and** structured AI responses | [docs.pydantic.dev](https://docs.pydantic.dev/latest/) |
| ORM | **SQLAlchemy 2.0** | Relational persistence, explicit database access | [docs.sqlalchemy.org](https://docs.sqlalchemy.org/en/20/) |
| Migrations | **Alembic** | Versioned schema changes | [alembic.sqlalchemy.org](https://alembic.sqlalchemy.org/en/latest/) |
| Database | **PostgreSQL** | Transactions, constraints, partial unique indexes, `SKIP LOCKED` | [postgresql.org/docs](https://www.postgresql.org/docs/) |
| CI/CD | **GitHub Actions** | Repo-native workflows, dispatch API, workflow events | [docs.github.com/actions](https://docs.github.com/en/actions) |
| Containers | **Docker + Docker Compose** | Repeatable local and server deployment | [docs.docker.com](https://docs.docker.com/) |
| Registry | **GitHub Container Registry** | Versioned images, digest references | [docs.github.com/packages](https://docs.github.com/en/packages) |
| AI | **LLM API behind `AIService`** | Provider abstraction, structured failure analysis | n/a |
| Testing | **Pytest + Playwright** | Backend unit and integration tests; browser E2E tests | [pytest](https://docs.pytest.org/) · [playwright](https://playwright.dev/docs/intro) |
| Quality | **Ruff + ESLint** | Python and TypeScript linting | n/a |
| Security scanning | **Trivy** | Container and dependency vulnerability scanning | [trivy.dev](https://trivy.dev/latest/) |
| Optional monitoring | Prometheus + Grafana | Operational metrics for ReleaseGuard itself | n/a |

### 6.2 Supporting libraries *(recommendation)*

| Concern | Choice | Notes |
|---|---|---|
| HTTP client (GitHub API, health checks) | `httpx` | Async, timeouts, no redirects for health checks |
| Retries and backoff | `tenacity` (in-process calls) + `jobs.run_after` backoff (across attempts) | Bounded retries with exponential backoff |
| GitHub App auth | `PyJWT` + `cryptography` | Sign the App JWT, exchange it for short-lived installation tokens |
| CI release auth | `PyJWT` `PyJWKClient` | Verify GitHub Actions OIDC tokens against GitHub's JWKS ([ADR-0006](adr/0006-release-registration-via-oidc.md)) |
| Password hashing | `argon2-cffi` (or `pwdlib`) | argon2id; never store plaintext |
| Sessions | Server-side sessions in Postgres + `HttpOnly`/`Secure`/`SameSite=Lax` cookie + Origin check | Same origin through Caddy ([ADR-0007](adr/0007-server-side-sessions-and-csrf.md)) |
| Worker | Plain async loop over a Postgres `jobs` table (`SELECT … FOR UPDATE SKIP LOCKED`) + interval sweeps | One mechanism for outbox, retries and schedules; no APScheduler or Redis ([ADR-0004](adr/0004-postgres-jobs-table.md)) |
| Config | `pydantic-settings` | Typed settings from environment variables |
| Type checking | `mypy` (backend), `tsc --noEmit` (frontend) | Run as CI gates |
| Frontend data fetching | TanStack Query | Caching, polling for in-progress deployments |
| Forms | React Hook Form + Zod | Typed client-side validation (the backend still validates) |
| API types | `openapi-typescript` | Generate frontend types from FastAPI's OpenAPI schema |
| Logging | `structlog` (JSON) | Correlation IDs per request, deployment and workflow run |

### 6.3 Deliberately excluded from v1
- **Kubernetes.** Docker Compose is enough. The product problem is release control, not cluster management.
- Multiple CI/CD providers and cloud platforms.
- Canary, blue-green and progressive delivery.
- Automatic remediation and autonomous rollback.
- Complex multi-tenancy and a policy language.
- Distributed tracing and a centralized logging platform.

---

## 7. Data model

PostgreSQL is the **source of truth**. Releases, deployment attempts, approval decisions, health observations and audit entries are **separate records**. The deployment is the aggregate: its approval state, rollback link and policy snapshot live on it, so nothing has to be kept in sync ([ADR-0003](adr/0003-deployment-aggregate.md)).

### 7.1 Entity-relationship diagram

```mermaid
erDiagram
    users ||--o{ workspace_members : "belongs to"
    workspaces ||--o{ workspace_members : has
    workspace_members ||--o{ sessions : has
    workspace_members ||--o{ member_invites : invites
    workspaces ||--o{ applications : owns
    workspaces ||--o{ integrations : connects
    integrations ||--o{ installation_repositories : lists
    workspaces ||--o{ audit_logs : records
    applications ||--o{ environments : has
    applications ||--o| setup_pull_requests : "set up by"
    applications ||--o{ releases : produces
    releases ||--o{ deployments : "deployed as"
    environments ||--o{ deployments : receives
    environments |o--o| deployments : "current deployment"
    deployments ||--o{ deployment_events : timeline
    deployments ||--o{ approval_decisions : gets
    deployments |o--o{ deployments : "rollback of"
    environments ||--o{ health_checks : monitored_by
    deployments |o--o{ health_checks : verified_by
    deployments ||--o{ ai_failure_reports : analyzed_by
    releases ||--o{ ai_release_notes : drafted_by

    users {
        uuid id PK
        string email UK "stored lowercased (CHECK)"
        string display_name
        string password_hash
        string status
        timestamptz created_at
    }
    workspaces {
        uuid id PK
        string name
        string slug UK
        jsonb settings "block_self_approval"
        timestamptz created_at
    }
    workspace_members {
        uuid workspace_id PK
        uuid user_id PK
        string role "admin|developer|reviewer|viewer"
        string membership_status
        timestamptz joined_at
    }
    member_invites {
        uuid id PK
        uuid workspace_id FK
        string email "stored lowercased; one open invite per workspace and email"
        string role "admin|developer|reviewer|viewer"
        bytea token_hash UK "SHA-256, never the token"
        uuid created_by FK
        timestamptz created_at
        timestamptz expires_at
    }
    sessions {
        uuid id PK
        bytea token_hash UK
        uuid user_id FK
        uuid workspace_id FK
        timestamptz created_at
        timestamptz expires_at
        timestamptz last_seen_at
        bytea github_install_state_hash "Connect's state, single use"
        timestamptz github_install_state_expires_at
    }
    login_attempts {
        uuid id PK
        string email "normalized, as submitted"
        string client_ip "IPv4, or IPv6 /64"
        bool succeeded
        timestamptz created_at
    }
    integrations {
        uuid id PK
        uuid workspace_id FK
        string provider "github"
        bigint installation_id "UK while pending or active"
        string account_login
        jsonb permissions_summary
        string status "pending|active|invalid|disconnected"
        string oauth_code "install callback's code, only while pending"
        timestamptz created_at
        timestamptz connected_at
        timestamptz disconnected_at
    }
    setup_pull_requests {
        uuid id PK
        uuid workspace_id FK
        uuid application_id FK "composite with workspace_id, UK"
        string status "requested|opened|needs_permission|failed"
        string deploy_method "ssh_compose|custom"
        int request_count "numbers the requests"
        string head_branch "always releaseguard/setup"
        string base_branch "the default branch, from GitHub"
        int pr_number
        string pr_url
        string permission_url "needs_permission only"
        string pr_state "open|closed|merged, as the worker last read it"
        timestamptz pr_checked_at "last refresh"
        string error_code
        uuid requested_by FK
        timestamptz created_at
        timestamptz updated_at
    }
    installation_repositories {
        uuid id PK
        uuid workspace_id FK
        uuid integration_id FK "composite with workspace_id, ON DELETE CASCADE"
        bigint github_repository_id "UK with integration_id"
        string owner
        string name
        string default_branch
        bool private
        bool archived
        timestamptz synced_at
    }
    applications {
        uuid id PK
        uuid workspace_id FK
        string name
        string description
        string repository_owner
        string repository_name
        bigint repository_id
        string default_branch
        string ci_workflow_path
        string deploy_workflow_path
        string status "active|archived"
        timestamptz created_at
        timestamptz updated_at
        timestamptz archived_at
    }
    environments {
        uuid id PK
        uuid workspace_id FK
        uuid application_id FK
        string environment_type "development|staging|production"
        string health_url
        int expected_status
        int check_interval_seconds
        int timeout_ms
        int failure_threshold
        int verify_successes
        int verify_timeout_seconds
        jsonb policy
        uuid current_deployment_id FK
        string health_status "unknown|healthy|unhealthy"
        int consecutive_failures
        timestamptz last_checked_at
        timestamptz next_check_at
        timestamptz created_at
    }
    releases {
        uuid id PK
        uuid workspace_id FK
        uuid application_id FK
        string version
        string commit_sha
        string branch
        string image_repository
        string image_tag
        string image_digest "sha256:..."
        string source "ci|manual"
        bigint workflow_run_id
        string workflow_url "from the OIDC claims"
        uuid created_by FK
        text release_notes
        timestamptz created_at
    }
    deployments {
        uuid id PK
        uuid workspace_id FK
        uuid release_id FK
        uuid environment_id FK
        string operation_type "deploy|rollback"
        string status
        uuid requested_by FK
        jsonb policy_snapshot
        timestamptz approval_expires_at
        uuid base_deployment_id FK
        uuid rollback_of_deployment_id FK
        text reason
        string idempotency_key
        bigint workflow_run_id
        string workflow_url
        string error_code
        text error_summary
        timestamptz created_at
        timestamptz dispatched_at
        timestamptz finished_at
    }
    deployment_events {
        uuid id PK
        uuid workspace_id FK
        uuid deployment_id FK
        string from_status
        string to_status
        uuid actor_id FK
        string source "user|policy|webhook|worker"
        jsonb details
        timestamptz created_at
    }
    approval_decisions {
        uuid id PK
        uuid workspace_id FK
        uuid deployment_id FK
        uuid reviewer_id FK
        string decision "approve|reject"
        text comment
        timestamptz decided_at
    }
    health_checks {
        uuid id PK
        uuid workspace_id FK
        uuid environment_id FK
        uuid deployment_id FK
        string kind "verification|scheduled|test"
        timestamptz checked_at
        string outcome "pass|fail|blocked"
        int http_status
        int response_time_ms
        string error_message "reason code only, 64 chars"
    }
    ai_failure_reports {
        uuid id PK
        uuid workspace_id FK
        uuid deployment_id FK
        string status "ok|unavailable"
        string error_code "reason code, set only when unavailable"
        string model_provider
        string model_id
        int analysis_version
        text summary
        string category
        string severity
        text probable_cause
        jsonb evidence_json
        jsonb recommendations_json
        timestamptz created_at
    }
    ai_release_notes {
        uuid id PK
        uuid workspace_id FK
        uuid release_id FK
        string status "ok|unavailable"
        string error_code "reason code, set only when unavailable"
        string model_provider
        string model_id
        int analysis_version
        string title
        text summary
        jsonb highlights_json
        timestamptz created_at
    }
    audit_logs {
        uuid id PK
        uuid workspace_id FK
        uuid actor_id FK
        string actor_type "user|system|ci"
        string action
        string target_type
        uuid target_id
        jsonb details_json
        string request_id
        timestamptz created_at
    }
```

To stay readable, the diagram doesn't draw two kinds of foreign key: `workspace_id` → `workspaces` on tenant tables (where no edge is shown) and the user references (`requested_by`, `created_by`, `reviewer_id`, `actor_id` → `users`). `sessions` references the membership, `(workspace_id, user_id)` → `workspace_members`, and so does `member_invites` through `(workspace_id, created_by)`; both go with that membership.

Six infrastructure tables sit outside the diagram:

| Table | Columns | Notes |
|---|---|---|
| `webhook_deliveries` | `delivery_id` PK, `event`, `received_at`, `processed_at`, `outcome` | Idempotent webhook intake |
| `jobs` | `id`, `workspace_id` (nullable for global sweeps), `kind`, `payload` jsonb, `status` (`pending/running/done/dead`), `run_after`, `attempts`, `max_attempts`, `locked_until`, `last_error`, `dedupe_key` UK, `created_at`, `updated_at` | Outbox, retry queue and scheduler in one ([ADR-0004](adr/0004-postgres-jobs-table.md)) |
| `instance_settings` | `name` PK, `key_id`, `nonce`, `ciphertext`, `updated_at` | Encrypted installation credentials (§7.2) |
| `github_app_registrations` | `id`, `workspace_id` FK, `requested_by_user_id` FK, `session_id` FK (nullable), `status`, `state_hash`, `state_expires_at`, `code`, `failure_reason`, `app_slug`, `created_at`, `updated_at` | GitHub App manifest flow (§7.2) |
| `setup_tokens` | `id` PK (always 1), `token_hash`, `created_at`, `used_at` | SHA-256 of the first-run setup token, never the token itself |
| `worker_heartbeats` | `worker_id` PK, `started_at`, `last_seen_at`, `github_status`, `github_reason`, `github_checked_at` | Worker liveness and GitHub reachability (§7.3) |

### 7.2 Key relationships
- One workspace owns many applications and has many members. **Every tenant table carries `workspace_id`**, and child tables reference their parent with a composite FK (for example `(application_id, workspace_id)` → `applications (id, workspace_id)`), so no row can point across workspaces.
- One application has three environments (unique `(application_id, environment_type)`) and produces many releases.
- One release can be deployed many times, to different environments.
- Each deployment references **exactly one** release and **one** environment. A rollback deployment also references the deployment it replaces (`rollback_of_deployment_id`).
- A deployment that needs approval has zero or more `approval_decisions`, at most one per reviewer.
- `environments.current_deployment_id` is the deployment whose artifact is live: it is set when a deployment **enters Verifying**. (It and `deployments.environment_id` form a cycle; create the FK after both tables, nullable.)
- A health check belongs to an environment and, when one exists, to the environment's current deployment at check time.
- Audit logs identify the workspace, the actor (user, system or CI) and enough context to explain the action later.
- `instance_settings` (SCRUM-128, ADR-0009) is **not** a tenant table: it holds the installation's own GitHub App credentials and AI key, one row per allowlisted `name` (primary key) with `key_id`, a 12-byte `nonce` and the AES-256-GCM `ciphertext`; the `name` is the associated data, so a ciphertext can't be moved to another row. The key is `SECRETS_ENCRYPTION_KEY` (optional; the API never returns a value). A stored row with a missing or wrong key stops startup with an error that names no value (`app/core/crypto.py`, `app/services/instance_settings_service.py`).
- `github_app_registrations` (SCRUM-130) is the instance-level state of the GitHub App manifest flow (`workspace_id` only records who started it): `status` (`awaiting_callback`, `converting`, `succeeded`, `failed`), the SHA-256 of the single-use `state` (bound to the starting session, 10 minutes), the manifest `code` (kept only while `converting`, CHECK; cleared on every outcome) and a `failure_reason`. A partial unique index allows one `converting` row. The API never returns the code or the state; the worker (SCRUM-143) converts the code.

### 7.3 Integrity, indexing and conventions
- Foreign keys on every relationship; never cascade-delete deployment, decision, event or audit history.
- **CHECK constraints** on every status, decision, role, kind and `operation_type` value (mirrored in Python enums), and on `image_digest ~ '^sha256:[0-9a-f]{64}$'`.
- **Unique constraints:** `workspaces.slug`, `(workspace_id, repository_id)` on active applications (partial index; archiving frees the repository), `(application_id, environment_type)` on environments, `(application_id, version)` on releases (plus `(application_id, workflow_run_id)` where `source = 'ci'`: one release per CI run), `(deployment_id, reviewer_id)` on decisions, `webhook_deliveries.delivery_id`, `jobs.dedupe_key`, `(workspace_id, idempotency_key)` on deployments (where not null), and on integrations `installation_id` and `(workspace_id, provider)` while `pending` or `active` (partial indexes: an installation is linked to one workspace at a time, and a disconnected one can be linked again), and `(integration_id, github_repository_id)` on `installation_repositories` (the picker's list, SCRUM-114: replaced by the worker's `github.sync_repositories` job, which runs once an installation turns `active` and only for an `active` one, and emptied by the disconnect). The API only reads it: `GET /integrations/github/repositories` (each row with the active application bound to it) and `POST /integrations/github/repositories/refresh` (SCRUM-115). `setup_pull_requests.application_id` is unique: one setup pull request per application, which a retry updates (SCRUM-119).
- **Single active deployment per environment:** `CREATE UNIQUE INDEX deployments_one_active_per_env ON deployments (environment_id) WHERE status IN ('queued','deploying','verifying')`. A unique violation maps to **409**.
- **Indexes:** `deployment_events (deployment_id, created_at)`, `jobs (locked_until) WHERE status = 'running'` (lease recovery), `deployments (environment_id, created_at DESC)`, `deployments (workspace_id, status, created_at DESC)` (also serves the approvals inbox), `deployments (release_id)`, `health_checks (environment_id, checked_at DESC)`, `jobs (run_after) WHERE status = 'pending'`, `environments (next_check_at)`, `audit_logs (workspace_id, target_type, target_id, created_at DESC)`.
- **Append-only history:** a trigger rejects `UPDATE`, `DELETE` and `TRUNCATE` on `audit_logs`, `deployment_events`, `approval_decisions`, `ai_failure_reports` and `ai_release_notes`; `approval_decisions` is also unique on `(deployment_id, reviewer_id)`.
- **`ai_failure_reports`** (SCRUM-83): the composite FK `(deployment_id, workspace_id)` keeps a report in its deployment's workspace. One CHECK ties the columns to `status`: `ok` means `summary`, `category`, `severity`, `probable_cause`, `evidence_json` and `recommendations_json` are all set and `error_code` is null; `unavailable` means all of them are null and `error_code` (a reason code, never an exception message) is set. `category` and `severity` are CHECKed against the Python enums (`AIFailureCategory`, `AISeverity`), `analysis_version >= 1`. Index `(deployment_id, created_at DESC)`. The JSONB columns map Python `None` to SQL NULL (`none_as_null`), not JSON `null`.
- **`ai_release_notes`** (SCRUM-141): the same shape for a release's drafted notes. The composite FK `(release_id, workspace_id)` keeps a row in its release's workspace. One CHECK ties the columns to `status`: `ok` means `title`, `summary` and `highlights_json` are set and `error_code` is null; `unavailable` means all three are null and `error_code` is set. `analysis_version >= 1`. Index `(release_id, created_at DESC)`; the newest row is the current draft. Append-only by trigger.
- **`health_checks`** (SCRUM-68) is append-only too, with one exception: triggers always refuse `UPDATE` and `TRUNCATE`, and refuse `DELETE` of a `verification` row (kept forever), but allow `DELETE` of a `scheduled` or `test` row (the retention sweep removes `scheduled` rows only; a `test` row is kept until a later cleanup). `deployment_id` is the environment's current deployment when the check ran (null when none); the composite FKs include `workspace_id`; `error_message` holds a reason code (at most 64 characters), never a URL or an exception message. Indexes: `(environment_id, checked_at DESC)`, `(deployment_id, checked_at)` where `deployment_id` is set, and `(checked_at)` where `kind = 'scheduled'` (retention).
- **Transactions** wrap "decision + transition + dispatch job" and every other state change with the jobs it implies.
- **All timestamps are stored in UTC** (`timestamptz`) and rendered in the user's local timezone.
- **Idempotency:** webhook deliveries by `delivery_id`; deployment requests by `Idempotency-Key`; jobs by `dedupe_key`; CI release registration by `(application_id, version)` (same digest → 200, different digest → 409).
- `worker_heartbeats` (SCRUM-131, instance-level, no `workspace_id`) is one row per worker process: `worker_id` (`host:pid:start epoch`), `started_at`, `last_seen_at` (refreshed every 15 s by a task of its own, so a long job doesn't stop it), and `github_status` (`reachable` / `unreachable` / `not_configured`), `github_reason` (a code only: `http_401`, `http_503`, `timeout`, `network`, `error`) and `github_checked_at` from a `GET /app` check every 5 min (10 s timeout, no retry). A heartbeat error is logged by class name and never stops the worker. The status endpoint that reads it is SCRUM-144.
- **Retention:** scheduled `health_checks` older than 14 days, `done` jobs older than 7 days and `worker_heartbeats` not seen for 1 day are deleted by the worker; `login_attempts` older than 24 h are deleted on the login path (SCRUM-110). A `member_invites` row (SCRUM-150) is deleted when it is accepted, when its creator is removed or stops being an Admin, when the person it is addressed to is removed, and, once expired, by the workspace's next invite; inviting the same email again replaces it. Nothing else is deleted.

> **Auditability principle:** never update a failed deployment to "successful" when a rollback happens. Keep the failure as history, create a **new** rollback deployment, and link the two. Records describe what actually happened.

---

## 8. Deployment state machine

Deployment status is a **state machine**, not a free-text field that any endpoint can overwrite. A **single backend service** (`deployment_service`) validates every transition. Every non-terminal state has an owner that moves it on, and a timeout, so nothing gets stuck ([ADR-0003](adr/0003-deployment-aggregate.md)).

### 8.1 State diagram

```mermaid
stateDiagram-v2
    [*] --> AwaitingApproval: policy requires approval
    [*] --> Queued: no approval needed
    AwaitingApproval --> Queued: approvals reached
    AwaitingApproval --> Rejected: reviewer rejects
    AwaitingApproval --> Expired: TTL passed (expiry sweep)
    AwaitingApproval --> Cancelled: requester or admin
    Queued --> Deploying: dispatch accepted (worker)
    Queued --> Failed: dispatch retries exhausted
    Queued --> Cancelled: requester or admin
    Deploying --> Verifying: run succeeded (webhook or reconcile)
    Deploying --> Failed: run failed, cancelled, or never appeared
    Verifying --> Succeeded: verification passed
    Verifying --> Unhealthy: threshold or timeout
    Succeeded --> [*]
    Rejected --> [*]
    Failed --> [*]
    Unhealthy --> [*]
    Cancelled --> [*]
    Expired --> [*]

    AwaitingApproval: Awaiting approval
```

### 8.2 States

| State | Meaning | Owner that moves it on | Typical next state |
|---|---|---|---|
| **Awaiting approval** | The policy requires reviewers | Reviewers; `expire_approvals` sweep (60 s) at `approval_expires_at` (the policy's `approval_ttl_hours`) | Queued, Rejected, Expired, Cancelled |
| **Queued** | Authorized (by reviewers or by policy); dispatch job pending | Dispatch job | Deploying, Failed, Cancelled |
| **Deploying** | Dispatched; the GitHub run is in progress | `workflow_run` webhook; reconcile sweep | Verifying, Failed |
| **Verifying** | The run succeeded; the artifact is live and being checked | Verification job | Succeeded, Unhealthy |
| **Succeeded** | Deployment and verification passed | — | *Terminal* |
| **Rejected** | A reviewer rejected it | — | *Terminal*; a new request can be made |
| **Failed** | Dispatch, the run, or run discovery failed (`error_code`: `dispatch_failed`, `run_failed`, `run_cancelled`, `run_not_found`) | — | *Terminal*; retry as a **new** deployment |
| **Unhealthy** | Live, but verification failed | — | *Terminal*; a rollback can be created |
| **Cancelled / Expired** | Withdrawn before dispatch, or the approval TTL passed | — | *Terminal* |

Queued, Deploying and Verifying are **active**: at most one per environment.

### 8.3 Transition rules
1. A deployment is created in **Awaiting approval** or **Queued**, decided by the environment policy in the creating transaction. There is no observable "pending" state.
2. A deployment whose policy requires approval **cannot** reach Queued until `min_approvals` approve decisions are recorded by authorized reviewers on the **current, unexpired, non-stale** request. A decision is accepted only if its author holds the right when it is recorded: after locking the deployment, `decide` re-reads their membership `FOR SHARE` and holds it until the commit, so a removal, disabling or role change that landed first refuses the decision (403), and a removal or role change that comes later waits and doesn't withdraw it.
3. The service **rejects invalid transitions** (409), even when a client calls the API directly. Terminal states never change.
4. **No concurrent deployments to one environment:** the partial unique index on active statuses makes the database refuse a second one (409). Several requests can wait in Awaiting approval; whichever is approved first executes, and approving another while one is active returns 409.
5. GitHub webhook deliveries are processed **idempotently**, and an event that implies a backwards or invalid move (for example `in_progress` after `completed`) is ignored and logged.
6. Cancelling is possible only before dispatch (Awaiting approval before its TTL, Queued), by the requester or an Admin. A Queued deployment is cancellable only until its dispatch job starts: the cancel locks the deployment and then that job, the same order as the worker, and refuses (409 `not_cancellable`) once the job is no longer untouched `pending`. To stop a running deploy, cancel the run in GitHub; the webhook then moves the deployment to Failed (`run_cancelled`).
7. A retry creates a **new** deployment. It never erases the failed attempt.
8. Entering **Verifying** sets `environments.current_deployment_id`, because the new artifact is live from that moment.

Implement transitions as one table, `ALLOWED_TRANSITIONS: dict[Status, frozenset[Status]]`, plus one function, `transition(deployment, to_status, actor, source, details)`. It checks the table, sets timestamps, writes a `deployment_events` row and an audit entry (its action comes from `audit_action(from, to)`: `deployment.requested` at creation, `approved` for Awaiting approval → Queued, `dispatched` for Deploying, `verifying`, `finished` for Succeeded/Failed/Unhealthy, and `rejected`, `cancelled`, `expired`; the approval decision itself is `deployment.approval_decided`; the actor is the user or the system, and a refused action writes none of them), enqueues the follow-up job (dispatch for Queued, verification for Verifying, AI analysis for Failed/Unhealthy when AI is enabled), and runs inside the caller's transaction. Unit-test **every** allowed transition and every forbidden pair.

---

## 9. REST API surface

*(Recommendation, derived from the spec's `api/v1` router modules.)* All routes are prefixed with `/api/v1`, need an authenticated session unless noted, and are scoped to the caller's workspace. FastAPI generates the OpenAPI docs: on the local stack they are at `http://localhost:8000/docs`. In production Caddy sends `/docs` to the frontend, so they aren't served on the public origin. To get the document without a server, run `uv run python -m app.scripts.export_openapi ../openapi.json` from `backend/`.

| Area | Method & path | Purpose | Min. role |
|---|---|---|---|
| Auth | `POST /auth/login` · `POST /auth/logout` · `GET /auth/me` | Session management; login is throttled (429 `too_many_attempts` + `Retry-After`) | public / any |
| Setup | `GET /setup/status` · `POST /setup` | First-run only: `{setup_required: true}`; `POST` (setup token + workspace + first Admin) → 201 and a session. Both are 404 once a workspace exists; wrong token 403 `invalid_setup_token` | public |
| Workspace | `GET /workspace` · `PATCH /workspace/settings` · `GET /workspace/members` · `PATCH/DELETE /workspace/members/{id}` (`id` is the user id) · `POST /workspace/members` | Workspace, `block_self_approval` (audited `workspace.settings_updated`; 422 for a null or unknown field), members (Admin only, the list too; `PATCH` takes `{role}`; 409 `last_admin` when it would leave no active Admin; removal keeps the user row; audited `member.role_changed` / `member.removed`). `POST` takes `{email, role}` → 201 `{id, email, role, expires_at, invite_url}`, the only time the link is shown (SCRUM-150; 409 `already_member`; audited `member.invited`) | Viewer / Admin |
| Invites | `POST /invites/accept` | `{token, display_name, password}` → 200 `{email}`, no session (the person then signs in). 403 `invalid_invite` for an unknown, used, replaced or expired link, or an account already in use; audited `member.joined` (§13.1) | public |
| Dashboard | `GET /dashboard/summary?from=&to=` | Summary cards, environment matrix, recent activity, pending approvals, failures and dead jobs (SCRUM-99). `from` included, `to` excluded, both need a time zone, 422 `invalid_date_range` when `from` isn't before `to`; default the 30 days up to now; the response returns the range it used (`range_from`, `range_to`) | Viewer |
| Applications | `GET/POST /applications` (create fills `repository_id` from the synced list; 422 `repository_mismatch` for an id listed under another name, or a listed name with another id) · `GET/PATCH /applications/{id}` (PATCH refuses the same contradictions, 422 `repository_mismatch`) · `POST /applications/{id}/archive` | Application CRUD | Viewer / Developer |
| | `POST /applications/{id}/setup-pr` (body `{deploy_method: ssh_compose\|custom}`) · `GET /applications/{id}/setup-pr` | Open (or update) the setup pull request from `releaseguard/setup` (SCRUM-119): 202 with the row (`requested`) and a `github.open_setup_pr` job, audited `application.setup_pr_requested`; a request still `requested` with the same `deploy_method` returns it with no second job (another method supersedes it: next `request_count`, its own job). 409 `application_archived`, `github_not_connected`, `repository_id_required`, `repository_not_in_installation`, `setup_not_renderable` (`details.field`, `details.code`, never the value). GET: 404 until requested | Developer / Viewer |
| | `GET /applications/{id}/connection` | The connection checklist (SCRUM-120): six items in order (`github_app`, `repository_listed`, `repository_id`, `setup_pull_request`, `first_release`, `first_deployment`), then one `health_url` item per environment (with `environment_id` and `environment_type`, from its newest test check), each `done`, `pending` or `failed` with `detail`, `fix_hint` and a `guide_url` into `docs/CONNECT_YOUR_REPOSITORY.md`; `complete` when all are done. Built from stored data only (never calls GitHub, never writes); a removed or invalid installation shows `github_app` as `failed`. 404 for another workspace's application | Viewer |
| Environments | `GET /applications/{id}/environments` · `GET/PATCH /environments/{id}` | Health config and environment **policy** | Viewer / Admin |
| Releases | `GET /applications/{id}/releases` · `GET /releases/{id}` · `POST /releases` | List, view, manual registration (fallback) | Viewer / Developer |
| | `POST /releases/ci` | CI registration with a **GitHub OIDC bearer token**; no session. 201 created, 200 replay of the same version and build, 401 bad token, 403 claims don't match an application (`oidc_binding_mismatch`), 409 version taken by another build | CI (OIDC) |
| Deployments | `GET /deployments?application_id=&environment_id=&environment_type=&release_id=&status=&actor=&from=&to=&rollback_of_deployment_id=` (newest first; `actor` is who requested it; `from` (included) and `to` (excluded) bound the creation time and need a time zone, 422 `invalid_date_range` when `from` isn't before `to`; `rollback_of_deployment_id` lists the rollbacks of one deployment) · `GET /deployments/{id}` · `GET /deployments/{id}/events` (oldest first; events of one transaction ordered by the state machine) | History and details (each item carries its application name, environment type, release version and requester name), timeline | Viewer |
| | `POST /deployments` (`Idempotency-Key` header) · `POST /deployments/{id}/cancel` | Request a deployment (created Awaiting approval or Queued); cancel before dispatch. 202 Queued, or Awaiting approval with `approval_expires_at` = now + the policy's `approval_ttl_hours`; 422 `environment_mismatch`, `promotion_required` (no Succeeded deployment in `promote_from`); 409 `environment_busy`. `Idempotency-Key`: 1 to 255 visible ASCII characters, unique per workspace; a replay (same release, environment, reason and requester) returns 202 with the original deployment and writes nothing; any other body or requester → 422 `idempotency_key_reused`. Cancel: 200 with the Cancelled deployment (its requester, or an Admin; another Developer → 403 `not_requester`); 409 `not_cancellable` (`details.status`) once it is past Queued, `expired` when its approval TTL has passed (the sweep moves it to Expired), or `dispatch_started` when the dispatch job already ran | Developer |
| Approvals | `GET /approvals?status=pending` | Inbox (`Page`, oldest first): deployments in Awaiting approval that can still be decided (not expired, not stale, application not archived), with release, approvals so far and promotion evidence | Viewer |
| | `POST /deployments/{id}/decisions` (`{decision: approve\|reject, comment?}`) | Approve or reject, 201 with the decision and the deployment. Reads the frozen `policy_snapshot`; `min_approvals` approvals queue it (dispatch job in the same transaction), one rejection ends it. 403 `forbidden` (also when the caller was removed, disabled or lost the role while the request was in flight), `self_approval_blocked` (approve only); 409 `approval_expired`, `not_awaiting_approval`, `application_archived` (archived since the request; the inbox leaves these out and the expiry sweep ends them), `approval_stale`, `already_decided`, `environment_busy`; 422 `comment_required` | Reviewer |
| Rollbacks | `GET /environments/{id}/rollback-candidates` · `POST /rollbacks` (`{environment_id, release_id, reason}`, reason 1 to 500 characters, surrounding spaces stripped) | Candidates (Viewer): `{environment_id, current, items}`, where `current` is the environment's current deployment (`deployment_id`, `release_id`, `version`, `image_digest`, `status`) or null, and `items` are the releases with a Succeeded deployment here except the current one (one row per release with its newest success: `release_id`, `version`, `image_digest`, `commit_sha`, `last_succeeded_at`, `deployment_id`; newest first, at most 50). `POST` (Admin/Developer) creates the rollback deployment: 202 Queued with a dispatch job, or Awaiting approval (no job) when `rollback_requires_approval` is on; the deployment's `rollback_of_deployment_id` is the environment's current deployment, which is never modified. 422 `nothing_to_roll_back` (no current deployment), `rollback_target_ineligible` (`details.reason`: `current` or `not_succeeded_here`), `environment_mismatch`; 409 `environment_busy`, `application_archived`, `rollback_pending` (gated: a rollback of the environment already awaits approval and can still be decided; `details.deployment_id` names it); 404 for another workspace's environment or release | Developer |
| Health | `GET /environments/{id}/health` · `GET /environments/{id}/health-checks` · `POST /environments/{id}/health/check-now` · `POST /environments/{id}/health/test` · `GET /environments/{id}/health/test` | Current status, history (SCRUM-74: `GET …/health-checks?kind=&deployment_id=&limit=` returns a list of `{id, kind, outcome, http_status, response_time_ms, error, checked_at, deployment_id}`, newest first; `kind` is `scheduled`, `verification` or `test`, and without it only scheduled and verification rows are returned, never `test`; `deployment_id` keeps the checks stamped with that deployment, i.e. its verification checks plus the scheduled checks taken while it was the current one (add `kind=verification` for verification checks only); `limit` 1 to 100, default 50; 422 on a bad value; 404 for another workspace's environment), enqueue an immediate check (check-now, SCRUM-72: 202 `{queued}`, `queued: false` while a check of the environment, scheduled or not, is pending or running; 409 `health_url_missing` / `application_archived`); health URL test (SCRUM-126): the same refusals and open-job rule, 202 `{queued, requested_at}`, and the worker stores a `kind = 'test'` `health_checks` row (no deployment) that never changes `health_status`, `consecutive_failures` or `last_checked_at`, is not purged by retention and, if the URL changed during the probe, is not stored; audit `environment.health_test_requested`; the GET returns the newest test `{outcome, http_status, response_time_ms, error, checked_at}` or `null` | Viewer / Admin (check-now, test POST) |
| GitHub | `POST /github/webhooks` (HMAC-verified, no session) · `GET /integrations` · `GET /integrations/github/install-url` (from `GITHUB_APP_SLUG`) · `POST /integrations/github/install-state` (201: the install link with a single-use state bound to the session) · `POST /integrations/github/callback` (with GitHub's OAuth `code` and that `state`; 202 `pending`, ownership checked by the worker; 200 if already linked here, and an active one queues a repository sync; 403 `invalid_install_state`; 403 `forbidden`, the state left unused, when the caller is removed, disabled or demoted while the request runs) · `GET /integrations/github/app` (Admin; where the App credentials come from, `env` / `store` / none, and the latest registration's status, never a value) · `POST /integrations/github/app/manifest` (Admin, 201: the App manifest, a single-use `state` bound to the session for 10 minutes and the GitHub `post_url`; 409 `github_app_configured`, `secrets_key_missing` or `github_app_conversion_in_progress`; 401 `unauthorized` when a logout or new login ends the session while the request runs, 403 `forbidden` when the caller is removed, disabled or demoted meanwhile) · `POST /integrations/github/app/callback` (Admin, `code` and `state`; 202, stores the code and queues `github.convert_app_manifest`; 403 `invalid_manifest_state`, 409 `github_app_configured`; 403 `forbidden` when the caller is removed, disabled or demoted while the request runs, and otherwise 401 `unauthorized` when a logout or new login ends the session, with nothing written) · `GET /integrations/github/repositories` (Admin/Developer; page of the synced list with `application_id`; 409 `github_not_connected`) · `POST /integrations/github/repositories/refresh` (202 `{queued}`; one pending job at most; audited) · `DELETE /integrations/{id}` (204, idempotent) | Webhook intake; App install and uninstall | system / Admin |
| AI | `POST /deployments/{id}/ai-analysis` · `GET /deployments/{id}/ai-analysis` · `GET /releases/{id}/release-notes` · `POST /releases/{id}/release-notes` | View (`GET`, Viewer) or request (`POST`, 202) the AI analysis of a Failed or Unhealthy deployment (Admin/Developer/Reviewer), or the AI release-notes draft of a release (Admin/Developer); both answer 409 `ai_disabled` when AI is off | Viewer / Developer |
| Audit | `GET /audit-logs?target_type=&target_id=&actor=&page=&page_size=` | Audit trail of the caller's workspace, newest first (`Page`, ≤ 100 per page), each entry with `actor_type`, `actor_id`, `actor_name`, `action`, target and `details`; a filter on another workspace's target or actor returns an empty page, not 404 | Viewer |
| Ops | `GET /healthz` · `GET /readyz` | Liveness and readiness of ReleaseGuard itself | public |
| System | `GET /system/status` (SCRUM-144) | Five items read from what the worker and the database recorded; the API never calls GitHub. `worker`: `status` `up`/`down` (down with no heartbeat row or a `last_seen_at` over 60 s old), `last_seen_at`, `start_command` and `dev_start_command`, chosen by `ENV` (SCRUM-145): in `production`, `docker compose --env-file .env -f infra/docker-compose.prod.yml up -d worker` and null; otherwise `docker compose -f infra/docker-compose.yml up -d worker` and `uv run python -m app.worker`. `migrations`: `at_head`, `current`, `head`. `github_app`: `configured`, `source` (`env`/`store`/null), `reachability` (`reachable`/`unreachable`/`not_configured` as the worker last recorded, `unknown` until it has checked) and `checked_at`. `webhooks`: `last_delivery_at` (newest stored delivery, each one passed the HMAC check). `ai`: `enabled`. Never a secret value, URL or reason text. 403 for any role but Admin, 401 without a session | Admin |

**Conventions:** JSON everywhere; cursor or page pagination on lists; errors use the shape `{ "error": { "code", "message", "details" } }` (`ErrorResponse` in OpenAPI). `code` is stable and machine-readable: `validation_error` (422; `details.errors` lists `loc`, `msg` and `type`, never the submitted input), `csrf_origin_mismatch` (403), `internal_error` (500; no exception text), plain-status codes such as `not_found` or `method_not_allowed`, and domain codes such as `environment_busy`. Status codes: `401` missing or invalid session, signature or OIDC token; `403` role failure, self-approval, or a foreign `Origin` on a state-changing request (a deployment request or cancel, decision, rollback, environment policy change, workspace settings change, manual release registration, setup pull request request, integration action (install start, connect callback, repository refresh, disconnect), application create, update or archive, or GitHub App setup start or callback also answers 403 `forbidden`, writing nothing, when the caller was removed, disabled or demoted while the request ran); `404` for resources in other workspaces (never confirm they exist); `409` invalid transition, an environment that already has an active deployment, a stale request, or a duplicate decision; `422` validation and ineligible targets; `429` login throttled (`too_many_attempts`, with `Retry-After`). Endpoints that trigger GitHub, health or AI work return `202` with the deployment or job reference; the work happens in the worker.

---

## 10. GitHub Actions integration

GitHub Actions **executes** CI/CD. ReleaseGuard **triggers** one controlled workflow and **receives** events to sync status, through a **GitHub App** with minimum permissions. All outbound GitHub calls run in the worker.

### 10.1 End-to-end flow

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant CI as TaskFlow ci.yml
    participant REG as GHCR
    participant RG as ReleaseGuard API
    participant W as Worker
    participant GH as GitHub Actions (deploy.yml)
    actor Rev as Reviewer
    participant App as TaskFlow env

    Dev->>CI: git push
    CI->>CI: lint, tests, Trivy
    CI->>REG: build & push image
    CI->>RG: POST /releases/ci (OIDC token, version, SHA, tag, digest, run_id)
    RG->>RG: register release, dev deployment Queued (policy) + dispatch job
    W->>GH: workflow_dispatch deploy.yml (release_id, image_digest, environment, deployment_id)
    GH-->>W: run id + URL (return_run_details)
    W->>RG: Queued → Deploying
    GH->>REG: pull exact digest
    GH->>App: deploy
    GH->>RG: workflow_run completed (signed webhook)
    RG->>RG: Deploying → Verifying, environment points to the release
    W->>App: verification health checks
    W->>RG: Verifying → Succeeded or Unhealthy
    Note over Dev,RG: staging: same path (auto or requested)
    Dev->>RG: request production → Awaiting approval
    Rev->>RG: approve → Queued + dispatch job (one transaction)
```

### 10.2 Workflow files (in the TaskFlow repository)

| File | Trigger | Responsibility |
|---|---|---|
| `ci.yml` | push / PR | Lint, tests, Trivy, build and publish the image, capture the digest; on the default branch or a tag, register the release with an OIDC token (`permissions: id-token: write`) |
| `deploy.yml` | `workflow_dispatch` **only** | Deploy one digest to one environment. Used for every environment **and** for rollback ([ADR-0005](adr/0005-single-deploy-workflow.md)) |

TaskFlow's [README § Workflows](https://github.com/hamdounisabri1/taskflow#workflows) describes both from its side.

`deploy.yml` sets `run-name: deploy-${{ inputs.deployment_id }}` and `environment: ${{ inputs.environment }}` on its job, so GitHub environment protection rules and environment-scoped secrets apply to production. Its steps: validate the four inputs, the triggering actor (ReleaseGuard only) and the host variables → refuse a run created more than 30 minutes ago → check that the digest exists in GHCR → SSH to the host, where the key's forced command pulls `ghcr.io/<owner>/taskflow@<digest>`, checks the digest again and starts the environment's Compose project.

**Dispatch contract** (checked against TaskFlow `deploy.yml` at commit `b53eb11`):

| Input | ReleaseGuard sends | TaskFlow `deploy.yml` | Differs? |
|---|---|---|---|
| `release_id` | the release's UUID | required string, lowercase UUID | no |
| `image_digest` | the release's `sha256:<64 hex>` | required string, `sha256:` plus 64 lowercase hex | no |
| `environment` | the environment type: `development`, `staging` or `production` | required choice of those three | no |
| `deployment_id` | the deployment's UUID | required string, lowercase UUID; also the `run-name` | no |

A workflow with a missing, extra or renamed input is defective: fix the workflow, not ReleaseGuard. Any "yes" in this table is a defect.

On a push, `ci.yml` registers the release with `POST /releases/ci`, sending `version`, `commit_sha`, `image_repository`, `image_tag` (equal to `version`), `image_digest` and `workflow_run_id`.

### 10.3 Dispatch inputs, correlation and callbacks
- **Inputs:** exactly `release_id`, `image_digest`, `environment` (`development|staging|production`), `deployment_id`. **Never** accept arbitrary shell commands, refs or targets from the API or the AI.
- **Dispatch** is a job. The worker calls the dispatch API (REST API version `2026-03-10`: 200 with `workflow_run_id`, `run_url`, `html_url`; the older version needed `return_run_details: true`) and stores the returned run id and URL, then moves the deployment to Deploying. Transient errors retry with backoff; after `max_attempts` the deployment becomes Failed (`dispatch_failed`). A refusal a retry can't fix (401/403/404/422, no active installation) fails it at once. The dispatch call is retried in place only when it provably never reached GitHub; after a 5xx, a read timeout or a 2xx without run details the run may exist, so every later attempt only looks up the run named `deploy-<deployment_id>` and never dispatches again. A deployment still Deploying `DEPLOY_TIMEOUT_SECONDS` after its dispatch fails (`run_failed`, reason `deploy_timeout`) without asking GitHub, so a lost installation can't block the environment.
- **Status** arrives through signed `workflow_run` webhooks. Each event is accepted only if its repository id, workflow path and `run-name` (`deploy-<deployment_id>`) match the deployment; otherwise it is logged and ignored.
- **Reconcile sweep** (worker, every 60 s): a deployment in Deploying with no update for 5 minutes has its run read from the API. If the run concluded, apply the result. If no run exists after `DISPATCH_TIMEOUT_SECONDS`, mark it Failed (`run_not_found`). This covers lost webhooks and tunnel outages.
- **Release registration:** `POST /releases/ci` verifies the OIDC JWT against GitHub's JWKS (`iss`, `aud` = `GITHUB_OIDC_AUDIENCE`, `exp`) and binds it to the application: `repository_id` equals the stored repository id, `workflow_ref` is the configured CI workflow on the default branch or a tag, and `sha` equals the body's commit SHA ([ADR-0006](adr/0006-release-registration-via-oidc.md)). The body's `workflow_run_id` must equal the token's `run_id`, the workflow's repository part comes from the token's `repository` claim (so a renamed repository still matches by id), and the release's `workflow_url` is built from the claims, never from the body. Only `push` and `workflow_dispatch` runs may register (`pull_request_target` and `workflow_run` run the default branch's workflow file but can build untrusted code), the release's `branch` comes from the token's `ref` (a body value must agree), and each CI run registers at most one release. A repository id bound to active applications in two workspaces is refused (409 `repository_ambiguous`). Tags are accepted as ADR-0006 allows: protect release tags in GitHub (tag rulesets) so only maintainers can push them. Code: `app/core/oidc.py` (verification), `app/services/release_service.py` (binding).

### 10.4 GitHub App
- **Permissions:** Actions read/write (dispatch, runs, logs), Metadata read, and Contents, Pull requests and Workflows write for the setup pull request only: only the setup-PR job (SCRUM-119) mints a token with the write permissions, scoped to one repository, enforced in code ([ADR-0008](adr/0008-github-app-permissions-for-setup-pull-requests.md)). Nothing else.
- **Webhook events:** `workflow_run` only.
- Short-lived installation tokens, cached and refreshed before expiry, used only in the worker.
- **Request user authorization (OAuth) during installation** is on, only to prove that the installer controls the installation: the worker exchanges the install callback's code for a user token once, reads `GET /user/installations` (plus `GET /user` or the installation's repositories, §10.5), revokes the token and never stores it (SCRUM-113).
- A separate development App (webhooks through a smee.io or cloudflared tunnel) and a production App. Registration steps, verification and key rotation: [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md).
- **Setup pull request** (SCRUM-119, `github.open_setup_pr`, `app/worker/handlers/github_setup.py`): `POST /applications/{id}/setup-pr` renders the files offline first (`setup_templates`), then queues the job. The worker re-checks the row (same `request_count`, still `requested`), the application, the active installation and the owner, re-renders, and calls `GitHubAppClient.open_setup_pull_request` with one token for that repository only (`SETUP_PR_PERMISSIONS`: contents, pull requests and workflows write, metadata read). It reads the repository **by id** (`GET /repositories/{id}`) and uses its current name from then on (a rename doesn't break it), refuses it when its owner is no longer the expected one (`repository_not_in_installation`) and refuses a default branch named `releaseguard/setup`, all **before any write**; then it builds a tree on the default branch's head, commits it, points `refs/heads/releaseguard/setup` at it (`_write_setup_ref`, the only ref it can write; created or **force-updated**, so commits pushed to that branch are replaced: edit `deploy.yml` after merging) and opens the pull request into the default branch, or updates the open one from that branch (found by head only) and retargets it at the current default branch. The PR body carries the rendered CI `register` job and the manual steps (deploy variables and secrets, the ADR-0008 mitigations). Outcomes: `opened` (number, URL, base); `failed`, `repository_not_in_installation` when the token mint's 422 says the repository isn't accessible to the installation (GitHub's message is matched, never kept); `needs_permission` (any other token mint 403/422, or a call answered 403 that isn't a rate limit: a 403 with `x-ratelimit-remaining: 0` or `retry-after` is transient) with `permission_url` = `GITHUB_WEB_URL/settings/installations/<id>`; `failed` with `branch_refused`, `github_refused` (another refusal), `github_not_connected` (the installation the job used is no longer the active one: disconnected or replaced during the call; the PR's number, URL and base are still stored) or a re-check's code; transient errors retry with backoff and end `failed`, `github_error` (`on_dead`). Audited `application.setup_pr_opened / setup_pr_needs_permission / setup_pr_failed` (system actor).
- **Setup pull request state** (SCRUM-120, `github.refresh_setup_pr`): GitHub sends no event for a pull request (only `workflow_run` is subscribed), so the worker asks. The `refresh_setup_prs` sweep (every 5 min) enqueues one job per window (`github.refresh_setup_pr:<id>:<pr number>:<window>`) for each `opened` row last seen `open`, of a non-archived application with a `repository_id`, in a workspace with an active installation (oldest `pr_checked_at` first, never checked first). The job re-checks the row, then calls `GitHubAppClient.get_pull_request_state` (`GET /repositories/{repository_id}/pulls/{n}`, by id so a rename doesn't break it) with a token limited to `pull_requests` read + `metadata` read (`PULL_REQUEST_READ_PERMISSIONS`) and one `repository_ids` entry, and stores `pr_state` (`open`, `closed`, `merged`) and `pr_checked_at`, only while the row is still that pull request and the installation it used is still the active one; a change of state is audited `application.setup_pr_state_changed`. `merged` is final: a late `open` or `closed` answer writes nothing. A 401/403/404, or a job that finds nothing to refresh, leaves the state unchanged and only stamps `pr_checked_at` (so the row falls behind the others instead of starving them); it is logged (no retry); transient errors retry with backoff. The connection checklist reads `pr_state`: `merged` is done (so is a succeeded deployment, for a repository set up by hand), `closed` is failed (request the pull request again), `open` is pending.

### 10.5 Defense in depth
Configure **GitHub environment protection rules** on the `production` environment (a deployment-branch rule allowing the default branch only, and administrator bypass turned off; **no** required reviewers, because ReleaseGuard is the approval gate and a run paused for a reviewer would exceed the workflow's 30-minute age limit). ReleaseGuard still enforces its own policy, so the product logic never depends on GitHub plan features.

> **Separation of duties:** ReleaseGuard decides whether a release may proceed. GitHub Actions performs the build and deployment. The backend never runs deployment shell commands.

---

## 11. Rollback design

A rollback is a **controlled redeployment of a previously published artifact**. Do not rebuild old source during an incident. Restore the exact, previously tested **image digest**, through the same `deploy.yml` path every deployment uses.

### 11.1 Manual rollback sequence
1. The user opens an unhealthy deployment or environment page.
2. ReleaseGuard lists **eligible** targets: releases that have a **Succeeded** deployment in this environment, have a digest, and are not the environment's current release.
3. The user picks a target and enters a **reason**; the dialog shows current vs. target version and digest.
4. The backend checks permissions, eligibility and the environment policy (`rollback_service.request_rollback`, which locks the environment row first). Refusals: 422 `nothing_to_roll_back`, `rollback_target_ineligible` (the target is the current release, or never Succeeded in this environment), `environment_mismatch`; 409 `application_archived`, and `rollback_pending` when gated and a rollback of the environment already awaits approval and can still be decided (a stale or expired request never blocks). Only `rollback_requires_approval` applies: `requires_approval` and `promote_from` do not.
5. A **new** deployment is created with `operation_type = rollback`, the target release and `rollback_of_deployment_id` = the environment's current deployment. If `rollback_requires_approval` is on, it starts in Awaiting approval; otherwise in Queued with a dispatch job. If another deployment is active in the environment, the database refuses it (409).
6. The worker dispatches `deploy.yml` with the target **image digest**.
7. ReleaseGuard tracks completion and runs verification.
8. The rollback deployment ends Succeeded or Unhealthy. The original keeps its status, and both are linked.

| Example | Value |
|---|---|
| Current production | v1.8.5, **Unhealthy** |
| Previous stable | v1.8.2, previously Succeeded in production |
| Operation | Deploy the immutable artifact for v1.8.2 |
| Result | New rollback deployment record, followed by verification |

### 11.2 Safeguards
- Only releases with a **published artifact** that previously **succeeded in this environment** can be selected.
- Current and target versions are both clearly shown **before** confirmation.
- Targets that break the environment policy are blocked.
- The single-active-deployment index applies to rollbacks too.
- Explicit confirmation is required and the reason is recorded.
- Health is verified after the rollback workflow completes.
- The original failed deployment is kept and **linked** to the rollback.

### 11.3 Later: automatic rollback
Add it only after manual rollback is proven. A conservative first rule: create a rollback **recommendation** when consecutive health checks fail right after a deployment. An authorized user still confirms the action.

---

## 12. AI deployment assistant

All AI calls go through a dedicated **`AIService`**, and they run only as **worker jobs** (`kind = ai_analysis` / `ai_release_notes`). When a deployment becomes Failed or Unhealthy and AI is enabled, `transition()` enqueues an `ai_analysis` job (`ai_analysis:<deployment_id>`); users can also request one. The job reads its evidence by stage (a failed run's job log, the verification checks, or the dispatch events), sanitizes it, calls the model with no transaction open and stores one `ai_failure_reports` row; it never writes to the deployment, its events or the audit log, and a dead job leaves an `unavailable` report (`provider_error`). The `ai_release_notes` job (payload `release_id`) drafts a release's notes the same way from stored rows only (the release, its CI notes and the application's previous release), writes one `ai_release_notes` row and nothing else, and its dead hook leaves an `unavailable` row (`provider_error`). **Deployments never depend on the AI provider.** A deployment succeeds or fails normally even if AI is down.

### 12.1 Service methods

| Method | Purpose |
|---|---|
| `analyze_deployment_failure()` | Analyze sanitized failure evidence and return a structured explanation |
| `summarize_pipeline_logs()` | Summarize selected logs from a workflow run |
| `generate_release_notes()` | Turn commit and PR metadata into readable release notes |
| `compare_deployment_failures()` | Find similarities among historical failures the user may see |

Each method returns `None` when AI is disabled, else an `AIResult(value, error_code, provider, model_id, version)`: `value` is set only for a valid answer, and `error_code` is the provider's code or `invalid_output` (never a raise).

### 12.2 Request and response

```jsonc
// request (built by the backend from sanitized evidence)
{
  "application": "TaskFlow",
  "version": "v1.8.5",
  "environment": "production",
  "failed_stage": "health_check",
  "logs": [
    "Container started",
    "Application initialization failed",
    "Health endpoint returned HTTP 503"
  ]
}
```

```jsonc
// structured response, validated against a Pydantic model before storage/display
{
  "summary": "Application failed during startup verification.",
  "category": "application_startup",
  "probable_cause": "Application initialization failure.",
  "recommendations": [
    "Inspect application startup logs.",
    "Check required environment variables.",
    "Verify database connectivity."
  ],
  "severity": "high"
}
```

The model is `FailureAnalysis` in `app/schemas/ai.py` (`extra="forbid"`; `summary` and `probable_cause` 1..2000 characters, `evidence` 0..10 items and `recommendations` 1..10 items, each up to 500 characters). A hand-written JSON schema with the same fields is sent as the structured-output format. Output that doesn't parse into it is never shown: it is stored as an `unavailable` report (`error_code` `invalid_output`). So is a failure whose job logs GitHub no longer has (`error_code` `logs_unavailable`): the worker reads the failed job's log with a read-only, repository-scoped installation token, and sanitizes it before anything else touches it.

Store the provider and model identifier, creation timestamp, related deployment and **analysis version** alongside each result so it can be audited.

### 12.3 Safety and data handling
- **Remove** secrets, tokens, passwords, private keys and sensitive user data before sending anything to an external provider.
- **Limit** log size and send relevant excerpts only: `sanitize_log` (`app/services/ai/sanitizer.py`) redacts the whole log first, then cuts the excerpt around the failed step and caps it at 8,000 characters.
- Treat logs and commit messages as **untrusted input**, because they may contain prompt-injection text.
- Model output **never** chooses tools, commands, repositories or deployment targets.
- Label probable causes as **AI-generated hypotheses**, not confirmed diagnoses.
- Apply the same workspace and application authorization **before** retrieving historical data.
- If the output fails validation or the provider times out, show "analysis unavailable" with a retry option. Never block a deployment flow.

> **AI boundary:** AI explains and recommends. It never approves releases, runs commands or starts rollbacks.

---

## 13. Security, reliability and auditability

ReleaseGuard has authority over production release decisions, so security is part of the architecture from the start.

### 13.1 Authentication and authorization
- Server-side sessions in Postgres: the cookie holds a random id, the table stores its hash; idle timeout 12 h, absolute 7 days, rotated on login ([ADR-0007](adr/0007-server-side-sessions-and-csrf.md)). Passwords hashed with argon2id. **Login throttling** (`login_attempts` in Postgres): at most 5 failures per (email, client IP) and 30 per client IP in 15 min, checked before the account lookup, so the 429 `too_many_attempts` (with `Retry-After`) is identical for known and unknown emails; a success clears that (email, IP) count. The client IP is the socket peer, or `X-Forwarded-For` only when the peer is in `TRUSTED_PROXIES` (Caddy; required in production, and uvicorn runs with `--no-proxy-headers`). A success restarts that (email, IP) count without refunding the per-IP budget. Accepted residual risk: there's no per-account cap across IPs (that would let strangers lock users out), so a botnet or a large IPv6 allocation (bucketed per /64) gets 5 tries per bucket per window.
- **CSRF:** one origin through Caddy, `SameSite=Lax` cookie, and an Origin check on every unsafe method (403 on mismatch). The webhook and OIDC endpoints are exempt because they don't use cookies.
- **First-run setup** (SCRUM-129, [ADR-0009](adr/0009-encrypted-instance-settings-and-setup-token.md)): while no workspace exists, every API start makes a new random setup token (only its SHA-256 is stored, in the one-row `setup_tokens`) and prints it once on stderr; an unused token issued under a minute earlier is kept, so several API processes starting together print one valid token. `POST /setup` takes the token plus the workspace and first Admin, claims the token atomically **before** creating anything and signs the Admin in; a wrong, missing or used token is 403 `invalid_setup_token`, counted in `login_attempts` under the key `setup` (same limits and 429 as login). Once a workspace exists both setup routes are 404.
- **Member invites** (SCRUM-150): an Admin invites an email with a role and hands over the returned link, `<SITE_ORIGIN>/invite#<token>` (no mail is sent; the token is in the fragment, so no server or proxy log sees it). The token is 256 random bits, only its SHA-256 is stored, and the link works once, for 7 days; inviting the email again replaces it. `POST /invites/accept` (public, under the Origin check) sets the name and password of a new user, or the password only of an active user without a membership (a removed member keeps their name, which history shows), never of an account in use. Removing or demoting an Admin cancels their open invites, and a disabled Admin's links are refused. The Admin sees the link, so invites don't prove who opens it: an Admin can always create a second account, and `block_self_approval` guards against mistakes, not against a dishonest Admin.
- Check workspace membership on **every** operation, and run RBAC checks in the **service layer**.
- Use short-lived, least-privilege GitHub credentials (installation tokens).

### 13.2 GitHub, webhook and CI security
- Use a **GitHub App** rather than a broad personal access token: Actions RW, Contents RW, Pull requests RW, Workflows RW, Metadata R (the write permissions are used only by the setup-PR job's repository-scoped token, SCRUM-119, enforced in code, ADR-0008); `workflow_run` events only.
- Keep private keys, installation tokens and webhook secrets **on the backend and worker only**.
- Validate webhook signatures with **HMAC-SHA256** (`X-Hub-Signature-256`) and a **constant-time comparison**, before parsing the body.
- Reject duplicate deliveries using `X-GitHub-Delivery` IDs.
- Authenticate CI release registration with **GitHub OIDC** and bind the token's `repository_id`, `workflow_ref` and `sha` to the application. No shared secret.
- **The install callback is untrusted** (its `installation_id` comes from a browser redirect anyone can craft), so linking proves ownership (SCRUM-113):
  1. **Connect** (`POST /integrations/github/install-state`, Admin) stores a random `state` on the Admin's session (SHA-256, 10 minutes, one per session) and returns the App's install link carrying it.
  2. With OAuth during installation on, GitHub redirects to Settings → GitHub with `code`, `installation_id`, `setup_action` and `state`. `POST /integrations/github/callback` holds the caller's membership (removed, disabled or demoted meanwhile: 403 `forbidden`, the state left unused), then claims the state **before any other write**, atomically, and commits the claim with the link, or with the 409 that refuses it, so it's used up even then; a missing, replayed, expired or other session's state is 403 `invalid_install_state` and writes nothing. It then records a `pending` link holding the code and enqueues `github.verify_installation`.
  3. The worker exchanges the code for a user token and marks the link `active` only if that user **controls** the installation, then revokes the token:
     - It must be in the user's `GET /user/installations`, which lists only our App's installations and supplies the account and permissions. Read access to one covered repository is enough to be listed, so this alone isn't proof.
     - **Personal account:** the account is the user (`GET /user`).
     - **Organization:** the user is an admin of every repository it covers. `GET /user/installations/{id}/repositories` must show admin on each one and list as many as `GET /installation/repositories`, which is the only installation-token call before the link is `active`. It is read only, and a refused installation's token is dropped.

     Otherwise the link becomes `invalid` with the reason (`code_exchange_failed`, `not_in_user_installations`, `not_installation_admin`, `no_user_authorization`, `github_unreachable`). The code is cleared on every outcome (a CHECK keeps it off non-pending rows), and the token is never stored. Codes are single use, so a GitHub failure after the exchange ends `github_unreachable` without a retry, and the Admin connects again.

  Only `active` installations are used. An installation linked (pending or active) to one workspace is refused for any other (409 `installation_unavailable`, without naming the holder).
- Rotate and revoke credentials when an integration is disconnected: disconnecting makes the installation unusable at once (dispatch reads only `active` integrations), and cached installation tokens are dropped with it (SCRUM-44).

### 13.3 Deployment safety
- No arbitrary deployment commands from users or from AI output.
- Deploy **immutable digests** only.
- Keep environment-specific secrets out of source code and frontend bundles.
- **One active deployment per environment**, enforced by a partial unique index.
- Check that each workflow run matches the expected repository, workflow and `run-name`.
- Record request, decision, dispatch, start, finish, failure and rollback events.

### 13.4 Health-check SSRF guard
Health URLs are fetched from inside the VPS, so a bad URL could reach Postgres or metadata endpoints. Allow only `http`/`https`, resolve the host and refuse private, loopback, link-local and multicast addresses (unless `HEALTH_CHECK_ALLOW_PRIVATE=true` for local dev), don't follow redirects, cap the response size, and re-check the resolved address on every request (DNS can change).

One function, `check_health_url` in `app/core/ssrf.py` (SCRUM-67), serves both processes:
- **On save** (`PATCH /environments/{id}`, API process): a static check with no DNS, because the API makes no outbound calls. It refuses a bad scheme, userinfo, no host, a bad port, `localhost`, numeric hosts (`2130706433`, `0x7f.1`) and a literal address that isn't public. Refusal is 422 `health_url_not_allowed` with `details.reason` (never the URL).
- **Verify window** (`PATCH /environments/{id}`): the stored and sent values together must satisfy `verify_timeout_seconds ≥ (verify_successes − 1) × 10 + ceil(verify_successes × timeout_ms / 1000)` (checks run 10 s apart); otherwise 422 `verify_timeout_too_short` with `details.minimum`, and nothing is written.
- **Per request** (`probe`, worker): resolve the host, refuse the URL if **any** address isn't public (IPv4-mapped IPv6, NAT64 and 6to4 are unwrapped or refused), then connect to the checked address (Host header and TLS SNI keep the original host), so DNS can't change between the check and the request. Redirects are never followed (a 3xx other than the expected status fails with `redirect_refused`), proxy environment variables are ignored, and reading stops after 64 KiB. Outcomes carry reason codes only (`blocked`, `timeout`, `connection_error`, `unexpected_status`), never exception text or the URL.
- The DNS lookup runs inside the probe's timeout (a timeout there is `blocked` / `unresolvable`), and a status outside 100..599 fails as `invalid_status`. The `environment.updated` audit entry stores a health URL as `scheme://host[:port]/path` only, because a query string can hold a token and `audit_logs` is append-only.
- `HEALTH_CHECK_ALLOW_PRIVATE=true` also admits private, loopback and link-local addresses (multicast and unspecified never); the settings refuse it when `ENV=production`.

### 13.5 Reliability and operational controls
- Bounded retries with **exponential backoff** for transient GitHub API failures (jobs table).
- **Idempotent** webhook, CI and deployment-request handlers.
- Database **transactions** around each state change and the jobs it implies.
- Every non-terminal deployment state has an owner and a timeout (expiry and reconcile sweeps).
- Background jobs are retryable and visible in the `jobs` table; dead jobs are surfaced on the dashboard.
- **Append-only** `audit_logs`, `deployment_events` and `approval_decisions` (trigger).
- PostgreSQL backups, with **regular restore tests**.
- **Correlation IDs** in logs for requests, deployments, jobs and GitHub workflow runs.

---

## 14. Development lifecycle process

This section defines **how we build** ReleaseGuard. It goes beyond the specification and applies whether the team is one person or several.

### 14.1 Lifecycle overview

```mermaid
flowchart LR
    A[Backlog<br/>issue created] --> B[Ready<br/>meets DoR]
    B --> C[In progress<br/>feature branch]
    C --> D[Pull request<br/>CI gates + review]
    D --> E[Merge to main]
    E --> F[CI: build, scan,<br/>push image]
    F --> G[Deploy to VPS]
    G --> H[Verify & demo]
    H --> I[Done]
    D -- changes requested --> C
```

The team works in **vertical slices**. Each sprint ends with something working that can be demoed, not a pile of models or screens. See [PROJECT_PLAN.md](PROJECT_PLAN.md).

### 14.2 Branching, commits and versioning
- **Trunk-based development.** `main` is always deployable and protected (PR plus green CI required). Both repos use the ruleset `protect-main` (PR required, rebase-merge only, no force-push or deletion, no bypass), applied by [`infra/github/setup-repo.sh`](../infra/README.md#github-repository-settings). Required status checks are added in Sprint 1, once CI exists.
- Short-lived branches: `feat/<scope>-<short-desc>`, `fix/…`, `chore/…`, `docs/…`, `test/…`. Merge each one before the next Task starts.
- **Conventional Commits:** `feat(api): block self-approval when policy enabled`. Scopes: `api`, `web`, `worker`, `db`, `github`, `ai`, `infra`, `docs`.
- **Rebase-merge** PRs so `main` keeps every commit (linear history, no merge commits). Each commit is a Conventional Commit with the Jira key that builds and passes on its own; fixups are folded in with `--autosquash` before review.
- **SemVer tags** for ReleaseGuard releases (`v0.1.0` at the end of Sprint 1, … `v1.0.0` at MVP). Generate the changelog from the commits.
- Record significant technical decisions as **ADRs** in `docs/adr/NNNN-title.md` (context, decision, alternatives, consequences) with `/new-adr`. Accepted so far: [0001](adr/0001-modular-monolith.md) modular monolith · [0002](adr/0002-deploy-by-image-digest.md) deploy by digest · [0003](adr/0003-deployment-aggregate.md) deployment aggregate · [0004](adr/0004-postgres-jobs-table.md) jobs table · [0005](adr/0005-single-deploy-workflow.md) one deploy workflow · [0006](adr/0006-release-registration-via-oidc.md) OIDC release registration · [0007](adr/0007-server-side-sessions-and-csrf.md) sessions and CSRF.

### 14.3 Definition of Ready (DoR)
An issue is **Ready** when it has:
- a user-facing goal ("As a Reviewer I can…") or a clear technical objective,
- acceptance criteria, including **failure paths**,
- the affected areas (`api`, `web`, `db`, …) and any migration needs,
- no unresolved dependencies,
- a size of **≤ 2 h** (split anything bigger; sizes are in `PROJECT_PLAN.md`). Sizes describe the work; there is no deadline (since 2 Dec 2026).

### 14.4 Definition of Done (DoD)
A change is **Done** when:
- [ ] acceptance criteria are met, including permission-denied and failure paths
- [ ] permissions are enforced in the backend and workspace scoping is verified
- [ ] unit and integration tests are added or updated, and CI is green (lint, types, tests, Trivy)
- [ ] the Alembic migration is included, reversible and tested on a fresh database
- [ ] the UI covers empty, loading, error and permission-denied states (where relevant)
- [ ] important actions write audit log entries
- [ ] docs, OpenAPI descriptions and `.env.example` are updated if behavior or config changed
- [ ] the change is deployed and checked on the VPS (from Sprint 6 onward)

### 14.5 Pull request checklist
Use this as the PR template (`.github/pull_request_template.md`):
```markdown
## What & why
## How to test
## Checklist
- [ ] Tests cover happy path + failure path
- [ ] Backend permission check + workspace scoping
- [ ] No secrets / tokens in code, logs or frontend bundle
- [ ] Migration reversible (if any)
- [ ] Audit events recorded (if state-changing)
- [ ] Screenshots (if UI)
```
For a solo developer, **self-review the diff the next day** before merging, and keep CI gates mandatory.

### 14.6 Local development environment
**Prerequisites:** Docker Desktop, Node.js LTS + pnpm, Python 3.12+ with `uv` (or pip/venv), Git, and the GitHub CLI.

```bash
cp .env.example .env                 # fill in local values
docker compose -f infra/docker-compose.yml up -d db   # Postgres only
cd backend && uv sync && uv run alembic upgrade head && uv run python -m app.scripts.seed
uv run uvicorn app.main:app --reload --no-proxy-headers   # http://localhost:8000/docs
uv run python -m app.worker                 # worker (second terminal)
cd ../frontend && pnpm install && pnpm dev   # http://localhost:3000
# or everything at once:
docker compose -f infra/docker-compose.yml up -d --wait   # db + backend (migrates + seeds) + frontend, hot reload
```

**Seed data:** one workspace, four users (one per role) and the TaskFlow application with its three environments. The seed creates no releases or deployments, and refuses `ENV=production`.

**Testing GitHub webhooks locally:** a **smee.io** channel forwards the **separate development GitHub App**'s deliveries to `http://127.0.0.1:8000/api/v1/github/webhooks` (`npx -y smee-client@5.0.0 --url <channel> --target …`); cloudflared is the byte-exact fallback. Start, stop, verify and Redeliver steps: [GITHUB_APP_SETUP.md § Run the webhook tunnel](GITHUB_APP_SETUP.md#run-the-webhook-tunnel). The endpoint answers `{"outcome": …}` for every signed delivery (`applied`, `duplicate`, `mismatch`, `ignored_state`, …) and 401 for a missing or invalid signature; `infra/scripts/webhook_echo.py` still checks the tunnel alone.

**Key environment variables (`.env.example`):**

| Variable | Used by | Notes |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | local compose `db` | `POSTGRES_PASSWORD` is required by `infra/docker-compose.yml`; its backend container builds its own `DATABASE_URL` for host `db` and passes the password as `PGPASSWORD`. Optional host ports: `DB_PORT`, `BACKEND_PORT`, `FRONTEND_PORT` (shell or `infra/.env`) |
| `DATABASE_URL` | backend, worker | `postgresql+psycopg://…`. Required. Tests use `TEST_DATABASE_URL` (a separate database, rebuilt from the migrations each run) |
| `SEED_PASSWORD` | seed script | Password of the seeded local users (default `releaseguard-dev`). The seed refuses `ENV=production` |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET` | backend, worker | **Backend only.** Never `NEXT_PUBLIC_*`. The key is a `.pem` file outside the repo (mounted read-only in containers); `GITHUB_APP_PRIVATE_KEY_PATH` holds its path. `GITHUB_APP_PRIVATE_KEY` is the PEM text itself (the path wins when both are set); it is also what the manifest flow stores encrypted in `instance_settings` (SCRUM-143), and the API and worker pick up stored credentials within 15 s. Local compose: the worker mounts the key's folder (`GITHUB_APP_KEY_DIR`, shell or `infra/.env`, default `~/.releaseguard`) at `/run/releaseguard` and reads the same file name there. Setup: [GITHUB_APP_SETUP.md](GITHUB_APP_SETUP.md) |
| `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET` | worker | The App's OAuth client. The secret is **backend/worker only**, never `NEXT_PUBLIC_*`. They exchange the install callback's code to check that the Admin can access the installation (SCRUM-113); either unset, `github.verify_installation` waits in `pending` |
| `GITHUB_WEB_URL` | worker | GitHub's web host for the OAuth token exchange (default `https://github.com`) |
| `GITHUB_APP_SLUG` | backend | The App's URL name (`github.com/apps/<slug>`); `GET /integrations/github/install-url` builds Settings → GitHub's **Connect** link from it. Not secret; empty means the page shows manual install steps |
| `GITHUB_API_URL` | worker | GitHub REST base URL (default `https://api.github.com`). The worker runs the GitHub jobs only when an App is configured: `GITHUB_APP_ID` with a private key in the env, or the credentials stored by the manifest flow (ADR-0009); otherwise they wait in `pending` |
| `SECRETS_ENCRYPTION_KEY`, `SECRETS_ENCRYPTION_KEY_PREVIOUS` | backend, worker | **Backend only; secret.** Optional. 32 random bytes in base64 (`openssl rand -base64 32`) that encrypt the `instance_settings` rows (AES-256-GCM, ADR-0009). Unset: nothing can be stored; with rows stored, an unset or wrong key stops startup with an error that prints no value. `_PREVIOUS` is the old key during a rotation (decrypt only, must differ from the current key). Back it up with `.env`: a lost key loses the stored secrets. `setup.sh` writes it, and **Create GitHub App** needs it ([SELF_HOSTING.md](SELF_HOSTING.md)) |
| `GITHUB_OIDC_AUDIENCE` | backend | Expected `aud` of CI OIDC tokens (for example `releaseguard`); not secret. Unset: `POST /releases/ci` refuses every token (fails closed) |
| `SITE_ORIGIN` | backend | The public origin (`https://<host>`) for the CSRF Origin check |
| `WORKER_POLL_INTERVAL_SECONDS`, `WORKER_JOB_LEASE_SECONDS`, `WORKER_BACKOFF_BASE_SECONDS`, `WORKER_BACKOFF_MAX_SECONDS` | worker | Idle poll (1 s), job lease before another worker may re-run a crashed job (300 s), retry backoff base · 2^(attempt−1) capped (5 s, 600 s) |
| `DEPLOY_TIMEOUT_SECONDS` | worker | The longest a deployment may stay Deploying after its dispatch before it fails (`run_failed`, reason `deploy_timeout`; default 3600) |
| `DISPATCH_TIMEOUT_SECONDS`, `RECONCILE_AFTER_SECONDS` | worker | How long after the dispatch GitHub may still not know the run before `run_not_found` (default 600), and how long a Deploying deployment may go without an event before the reconcile sweep reads its run from the API (default 300) |
| `HEALTH_CHECK_ALLOW_PRIVATE` | worker | `true` only in local dev, to allow health URLs on private addresses (default `false`; the API and worker refuse to start with it `true` when `ENV=production`) |
| `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL`, `AI_TIMEOUT_SECONDS` | worker | AI can be disabled by leaving the key empty (secret: never `NEXT_PUBLIC_*`). `AI_PROVIDER` is `anthropic`; `AI_MODEL` defaults to `claude-opus-5-5`; `AI_TIMEOUT_SECONDS` defaults to 120 (5..600) and, with a key set, `AI_TIMEOUT_SECONDS` + 10 (a 5 s minimum log fetch and a 5 s margin) must not exceed 90% of `WORKER_JOB_LEASE_SECONDS` (the SDK never retries: the fetch and one call fit in the job's lease) |
| `NEXT_PUBLIC_API_BASE_URL` | frontend | The only public variable (`/api/v1` behind Caddy) |
| `LOGIN_MAX_FAILURES_PER_ACCOUNT`, `LOGIN_MAX_FAILURES_PER_IP`, `LOGIN_THROTTLE_WINDOW_SECONDS` | backend | Login throttling (defaults 5, 30, 900 s) |
| `TRUSTED_PROXIES` | backend | Comma-separated IPs/CIDRs of the reverse proxy (Caddy) whose `X-Forwarded-For` gives the client IP. Empty: the socket peer is used. **Required in production** (a warning is logged without it). Never `*`; run uvicorn with `--no-proxy-headers` |
| `SITE_DOMAIN` | production compose `proxy` | Host name Caddy serves and gets a certificate for (`localhost`: Caddy's local CA). Read by Compose interpolation, so run with `--env-file` (SCRUM-94) |
| `BACKEND_IMAGE`, `WORKER_IMAGE`, `FRONTEND_IMAGE` | production compose | Image references, pinned by digest (`…@sha256:…`); unset, the images are built from the repo |
| `RELEASEGUARD_ENV_FILE` | production compose | The env file the containers read (default `../.env`, required, `chmod 600`) |
| `CORS_ORIGINS`, `LOG_LEVEL`, `ENV` | backend | `CORS_ORIGINS` is used only when `ENV=local` (frontend and API on different ports) |
| `GRAFANA_ADMIN_PASSWORD`, `GRAFANA_PORT` | monitoring overlay `grafana` | Optional overlay only (`infra/docker-compose.monitoring.yml`, SCRUM-98). The password of Grafana's `admin` (secret; the overlay refuses to start without it) and its port on `127.0.0.1` (default 3001). Read by Compose interpolation: the shell in dev, a separate `.env.monitoring` passed as a second `--env-file` in production, never `.env`, which the app containers load whole |

### 14.7 Environments for ReleaseGuard itself

| Environment | Where | Purpose |
|---|---|---|
| **Local** | Developer machine, Docker Compose | Day-to-day development |
| **CI** | GitHub Actions runners, ephemeral Postgres service | Automated tests and builds |
| **Demo / production** | Single VPS, Docker Compose, Caddy or Nginx with TLS | Public portfolio demo |

**Secrets:** local `.env` files (git-ignored), **GitHub Actions encrypted secrets** for CI, and an environment file on the VPS readable only by the deploy user (`chmod 600`). Never commit secrets. Run `gitleaks` in CI *(recommendation)*.

### 14.8 CI/CD pipeline for ReleaseGuard

```mermaid
flowchart LR
    PR[PR / push to main] --> L[Lint<br/>Ruff · ESLint]
    L --> T[Type-check<br/>mypy · tsc]
    T --> U[Backend tests<br/>pytest + Postgres service]
    T --> W[Frontend tests<br/>unit + build]
    U --> B[Build Docker images]
    W --> B
    B --> S[Trivy scan<br/>fail on HIGH/CRITICAL]
    S -->|main only| P[Push to GHCR<br/>tag + digest]
    P --> D[Deploy to VPS<br/>compose pull + up · alembic upgrade]
    D --> E[Smoke test /healthz]
```

Workflows in `releaseguard/.github/workflows/`: `ci.yml` (all PRs), `release.yml` (main or tags: build, scan, push, deploy), and `nightly.yml` (the Playwright E2E through `infra/e2e/run.sh`: daily, by hand, on `main` and on PRs that touch what it covers; not a required check).

### 14.9 Testing strategy

```mermaid
flowchart TB
    E2E["E2E (Playwright): few, critical journeys"]
    API["API tests (pytest + httpx): auth, RBAC, workspace isolation, validation"]
    INT["Integration (pytest + real Postgres): repositories, transactions, approval flow, webhook handling"]
    UNIT["Unit (pytest): state machine, permissions, policies, sanitizer, AI schema"]
    E2E --- API --- INT --- UNIT
```

| Layer | Scope | Tool | Target |
|---|---|---|---|
| Unit | Services, permission rules, state transitions, policy evaluation, SSRF guard, log sanitizer, AI response schema | pytest | **100% of state-machine transitions and permission rules**; ≥ 80% of the services package |
| Integration | Repositories, constraints (single active deployment, append-only triggers), approval → job → dispatch, job runner and sweeps, webhook handling, OIDC verification (local JWKS), GitHub mocked with `respx` | pytest + Postgres container | All service-level flows |
| API | Authentication, authorization, validation, **workspace isolation**, CSRF Origin check | pytest + `httpx.AsyncClient` | Every router has allowed, denied and cross-workspace tests |
| E2E | Request → approve → status update → rollback UI | Playwright | The demo script runs green |
| Failure-path | GitHub dispatch timeout and retries exhausted, run never appears, lost webhook (reconcile), duplicate and out-of-order webhooks, invalid OIDC token or claim mismatch, rejected/expired/stale approval, concurrent deployment 409, unhealthy endpoint, SSRF-blocked URL, rollback failure, AI unavailable | pytest (+ Playwright) | Each has at least one test ([map](reports/failure-paths.md)) |
| Frontend unit | Status badges, formatters, hooks | Vitest + Testing Library *(recommendation)* | Key components |

**E2E setup (SCRUM-103):** `bash infra/e2e/run.sh` runs the Playwright tests (`frontend/e2e/`) against the compose stack with the overlay `infra/docker-compose.e2e.yml`, in its own project, and removes it afterwards. GitHub is a local fake (`infra/e2e/fake_github.py`) and the test sends the signed `workflow_run` webhook itself, so no real GitHub, key or secret is involved. The journeys cover request, approve, deploy, roll back, a Viewer who can't act and a rejected request. Details: `.claude/rules/testing.md`.

**Test data:** factories (`factory_boy` or plain builders); each test runs in a transaction that is rolled back. **Never** call the real GitHub or AI APIs in CI. Use mocks and recorded fixtures.

### 14.10 Quality gates

| Gate | Tool | Blocks merge? |
|---|---|:-:|
| Python lint and format | `ruff check`, `ruff format --check` | ✅ |
| Python types | `mypy app` | ✅ |
| TS lint and types | `eslint`, `tsc --noEmit` | ✅ |
| Tests | pytest, Vitest, Playwright (main) | ✅ |
| Container and dependency vulnerabilities | Trivy (`--severity HIGH,CRITICAL --exit-code 1`) | ✅ |
| Secret scanning | gitleaks / GitHub secret scanning | ✅ |
| Migration check | `alembic upgrade head` on an empty database + `alembic check` | ✅ |

Use `pre-commit` hooks for Ruff, ESLint, Prettier and gitleaks to catch problems before they reach CI.

### 14.11 Logging and observability
- Structured **JSON logs** (`structlog`) with `request_id`, `workspace_id`, `user_id`, `deployment_id` and `workflow_run_id` where relevant.
- A middleware generates or propagates an `X-Request-ID` header.
- `GET /healthz` (liveness) and `GET /readyz` (database reachable) for ReleaseGuard itself.
- The worker logs each job's start, finish, retry and failure.
- **Metrics (optional, SCRUM-98):** `GET /metrics` at the backend's root, in Prometheus format, computed from the database on each scrape: `releaseguard_deployments{status}`, `releaseguard_environments{health_status}`, `releaseguard_jobs{kind,status}` (pending, running, dead), `releaseguard_oldest_due_job_age_seconds` and `releaseguard_worker_last_seen_age_seconds` (absent until a worker has run). Installation-wide counts only, labelled with enum values. It is private: no authentication, outside OpenAPI and refused by Caddy. A database failure answers 503. The overlay `infra/docker-compose.monitoring.yml` adds Prometheus and a provisioned Grafana dashboard on `127.0.0.1` (`infra/README.md` § Monitoring).

### 14.12 Operations runbooks
**Backup and restore:**
- Run `pg_dump` nightly (cron on the VPS) to a compressed file, keep 7 daily and 4 weekly copies, and copy them off-host.
- **Test the restore** monthly (and in `nightly.yml` if possible): restore into a scratch container, run `alembic current` and a row-count sanity check.

**Deploying ReleaseGuard:** a release tag deploys through `release.yml` ([infra/README.md § Release](../infra/README.md#release)); an installation built from a clone is updated as in [SELF_HOSTING.md § Operate](SELF_HOSTING.md#operate). Migrations run in the one-shot `migrate` service. Health check:
```bash
curl -fsS https://<host>/healthz
```

**Rolling back ReleaseGuard itself:** pin the previous image digests in `.env` (`BACKEND_IMAGE=ghcr.io/…@sha256:…`) and run `docker compose up -d`. Migrations must stay **backward-compatible for one release** (expand, then contract) so that code rollback is safe.

**Incident in a managed app (TaskFlow):** open the deployment → read the AI analysis and evidence → choose a rollback target → confirm with a reason → verify health → write a short post-incident note.

### 14.13 Documentation standards
- `README.md`: overview, architecture diagram, features, local setup, demo credentials (non-production only).
- `docs/`: this guide, the project plan, ADRs, the ER diagram and the API guide (link to `/docs` OpenAPI).
- Each module carries a docstring explaining its responsibility. Comments explain **why**, not what.
- `CLAUDE.md` (short project instructions) and `.claude/rules/*.md` (path-scoped coding rules) carry the conventions in this guide for Claude Code. Update them in the same change as any new rule, tool or convention. See [AI_TOOLING.md](AI_TOOLING.md).

---

## 15. Frontend screens and UI principles

| Screen | Main content and actions |
|---|---|
| **Login** | Sign-in, session state, error handling, workspace selection if needed |
| **Dashboard** | App summary, environment status, recent deployments, pending approvals, failures needing attention |
| **Applications list** | Search, filter, create, edit, archive, open details |
| **Application details** | Repo metadata, environments, current versions, releases, deployment history |
| **Environment details** | Current release, health status, check history, deployment history, policy config |
| **Release details** | Version, commit, image digest, build result, release notes, deployment targets |
| **Deployment details** | State timeline, initiator, approver, workflow URL, logs and errors, health checks, rollback action |
| **Approvals inbox** | Pending production requests, release evidence, approve and reject, reviewer comments |
| **AI analysis** | Failure summary, probable cause, evidence excerpts, suggested next steps |
| **Settings** | Members, roles, GitHub integration, environment policy, notification preferences |

### UI principles
- Show **environment and version** next to every deployment status. Avoid lists that show status alone.
- Keep **deployment status** visually separate from **application health**. A deployment can finish while the app is unhealthy.
- Use **confirmation dialogs** for production deploys and rollbacks.
- Show **approver identity and timestamp** wherever an approval is relevant.
- Make failed workflow links and error summaries **easy to find**.
- Give every major screen **empty, loading, error and permission-denied** states.
- Use one consistent status vocabulary and color mapping across the app (for example Succeeded = green, Unhealthy = amber, Failed = red, Awaiting approval = blue).

---

## 16. Roadmap summary

Six vertical slices. Each one ends in a working demo. There are no planned dates: each sprint runs until its Tasks are done, and its real start and close are recorded in [PROJECT_PLAN.md §3](PROJECT_PLAN.md#3-sprint-dates), which has the full detail.

| Phase | Scope | Definition of done |
|---|---|---|
| 1. Foundation | Next.js, FastAPI, Postgres, migrations, auth, workspace roles, app and env CRUD | A user can sign in, create an app and configure its environments |
| 2. Releases and tracking | OIDC release registration, `deploy.yml`, worker + jobs table, dispatch, webhooks, reconcile, state machine, history pages, repository picker, connect repository (setup pull request, live checklist) | A real CI run creates a release, its dev and staging deployments are tracked live, and a user connects their own repository from the UI |
| 3. Approval engine | Environment policy, decisions, expiry and stale rules, production gate, audit UI | A production deployment cannot proceed without the required approval |
| 4. Health and rollback | Verification and scheduled HTTP checks, SSRF guard, health URL test, env health, manual rollback | A failed or unhealthy release can be replaced by an earlier known-good artifact |
| 5. AI assistant | Sanitized log analysis, structured summaries, release notes, saved reports | A failed deployment shows a useful AI explanation without controlling operations |
| 6. DevOps delivery | Dockerization, CI for ReleaseGuard, test automation, Trivy, VPS deploy, backups, monitoring, self-hosting setup (`setup.sh`, first-run wizard, GitHub App manifest flow, system status) | The platform is deployed, anyone can run their own instance from a clone, and the end-to-end demo is repeatable |

---

## 17. MVP acceptance criteria and demo script

### 17.1 Acceptance criteria
A polished dashboard **without** a real CI/CD connection does **not** meet the project goal.

| Area | Criterion |
|---|---|
| Application setup | An admin can connect a GitHub repository and configure three environments. |
| Release registration | A successful CI workflow creates a release record with commit SHA and image digest. |
| Staging | A release can be deployed to staging through GitHub Actions, and its status appears in ReleaseGuard. |
| Production gate | A developer cannot trigger production deployment until the required approval is recorded. |
| Auditability | The system records who requested, approved, rejected and executed each deployment. |
| Health | The system records HTTP health checks and marks the environment unhealthy after the failure threshold. |
| Rollback | An authorized user can select an earlier successful artifact and trigger a new rollback deployment. |
| AI | A failure detail page shows a structured explanation based on sanitized failure evidence. |
| Security | Workspace data is isolated, role checks run in the backend, and webhook signatures are validated. |
| Delivery | ReleaseGuard runs through Docker Compose on a reachable environment, with a documented setup and backup procedure. |

### 17.2 Demo script (≈ 10 minutes)
Prepare **both** a good build and a deliberately failing health-check build in advance.
1. Open the dashboard and show TaskFlow's dev, staging and production versions.
2. Open a newly registered release: commit SHA, image digest, GitHub Actions run.
3. Show the completed staging deployment and its passing health check.
4. As a **developer**, request a production deployment.
5. Switch to a **reviewer** and approve. Show the decision in the audit history.
6. Show GitHub Actions receiving the production dispatch and deploying the image.
7. Show the deployment detail view: workflow URL, timestamps, health result.
8. Trigger the prepared **unhealthy** release and watch the environment turn unhealthy.
9. Open the AI analysis: summary and recommendations.
10. Run a **manual rollback** to the previous stable digest and confirm health is restored.
11. Finish on the **immutable history**: the original failed deployment and the separate rollback deployment.

> **Narrative:** the value is not "I connected Docker to a dashboard". The value is an **auditable release lifecycle**: artifact identity, environment promotion, human approval, deployment execution, post-deployment verification and recovery.

### 17.3 Portfolio evidence to publish
- A README with an architecture diagram, feature list, local setup and demo credentials (non-production).
- Screenshots or a short walkthrough video: approvals, failed deployment, AI analysis, rollback.
- The sample TaskFlow repository with documented workflows.
- API documentation and a database relationship diagram.
- A test report and security scan output, with secrets removed.

### 17.4 CV-ready project description
Use this **only after** the matching features are actually implemented. Remove any bullet the working project does not yet demonstrate.

> **ReleaseGuard: Deployment Approval & Rollback Management Platform**
> *Next.js · FastAPI · Python · PostgreSQL · Docker · GitHub Actions · AI*
> - Developed a full-stack deployment management platform to track application releases across development, staging and production environments.
> - Implemented a role-based approval engine to control production deployments, with deployment history and audit logging.
> - Integrated GitHub Actions for CI/CD execution, Docker image management and deployment status synchronization.
> - Developed health-check monitoring and controlled rollback workflows to recover from unsuccessful deployments.
> - Integrated an AI-powered assistant to analyze pipeline failures, summarize deployment logs and generate troubleshooting recommendations.
> - Containerized the application with Docker and implemented automated testing and security scanning pipelines.

---

## 18. Risks and mitigations

| Risk | Why it matters | Mitigation |
|---|---|---|
| GitHub integration complexity | Dispatch, webhook delivery and permissions can each fail independently | One repo and **one** deploy workflow; run id from the dispatch response; idempotent webhooks; job retries; reconcile sweep |
| Incorrect deployment status | Callbacks can arrive twice, out of order, or not at all | Validate transitions; match run id and `run-name`; ignore duplicates; reconcile stuck deployments from the API |
| Unsafe production action | A permission bug could allow an unauthorized deployment | Backend RBAC, frozen approval policy, audit logs, DB-enforced single active deployment |
| Forged release registration | Anyone who can call the API could register a malicious digest | GitHub OIDC bound to repository id, workflow and SHA; promotion rules before production |
| SSRF through health URLs | The worker runs inside the VPS network | SSRF guard: scheme allowlist, private-address block, no redirects |
| Mutable image tag | A tag could later point to a different artifact | Store and deploy the **digest** |
| False health signal | One request can fail because of a transient network issue | Timeout, threshold and consecutive-failure policy; keep deployment status separate from env health |
| AI hallucination or sensitive log exposure | Wrong causes; logs may contain secrets | Sanitize and minimize logs; validate structured output; label hypotheses; AI is read-only |
| Scope expansion | Kubernetes, multi-cloud and advanced strategies delay the core | Finish the end-to-end Docker + GitHub Actions MVP first; later extensions stay in the backlog |
| Solo bandwidth *(added)* | One person covers frontend, backend, DevOps and AI | Vertical slices, Tasks of ≤ 2 h, no deadline (sprints close when done), demo at the end of each sprint |

---

## 19. References

| Reference | URL |
|---|---|
| Next.js App Router | https://nextjs.org/docs/app |
| FastAPI: Bigger Applications / APIRouter | https://fastapi.tiangolo.com/tutorial/bigger-applications/ |
| GitHub REST: Create a workflow dispatch event | https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event |
| GitHub Actions: Managing environments | https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments |
| GitHub: Validating webhook deliveries | https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries |
| GitHub Apps: About creating GitHub Apps | https://docs.github.com/en/apps/creating-github-apps/about-creating-github-apps |
| Docker | https://docs.docker.com/ |
| PostgreSQL | https://www.postgresql.org/docs/ |
| SQLAlchemy 2.0 | https://docs.sqlalchemy.org/en/20/ |
| Alembic | https://alembic.sqlalchemy.org/en/latest/ |
| Pydantic | https://docs.pydantic.dev/latest/ |
| Pytest | https://docs.pytest.org/ |
| Playwright | https://playwright.dev/docs/intro |
| Trivy | https://trivy.dev/latest/ |

> API behavior, plan limitations and product capabilities change over time. Check the current documentation before relying on a specific GitHub feature.

---

**Final build recommendation:** build ReleaseGuard around **one convincing end-to-end path**: register a release → deploy to staging → request and approve production → dispatch a GitHub Actions workflow → verify health → roll back to an earlier immutable artifact. Once that path is reliable, add the AI assistant and polish the dashboard.
