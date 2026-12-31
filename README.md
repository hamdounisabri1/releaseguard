# ReleaseGuard

**Deployment approval and rollback manager** for small teams.
Next.js · FastAPI · PostgreSQL · Docker · GitHub Actions · AI-assisted failure analysis

ReleaseGuard is not a CI/CD engine. GitHub Actions builds and deploys. ReleaseGuard decides whether a release may proceed, records every approval, triggers the approved workflows, verifies health and coordinates rollback to a known-good image digest.

> 🚧 **Status: Sprint 6 in progress.** Sprints 1 to 5 are done: sign-in, roles and workspace isolation, applications and environments, release registration from CI, the worker, deployment tracking with a live timeline, the GitHub integration, connecting your own repository from the UI, the approval gate (approvals inbox, environment policy, cancel, idempotent requests and the audit log), health checks and rollback (SSRF-guarded health checks, verification, the health URL test, health history and rollback to an earlier digest), and the read-only AI assistant (failure analysis from sanitized logs and AI release notes). Sprint 6 (production delivery, self-hosting and polish) is under way. There is no deadline: each sprint runs until its Tasks are done, and the MVP `v1.0.0` ships when Sprint 6 closes.

## Roadmap

| Sprint | Started | Closed | Goal | Release |
|---|---|---|---|---|
| 0 Setup ✅ | 23 Nov 2026 | 24 Nov 2026 | Repos, GitHub App, tooling, ADRs | none |
| 1 Foundation ✅ | 26 Nov 2026 | 28 Nov 2026 | Auth, RBAC, applications and environments, CI | `v0.1.0` |
| 2 Releases and tracking ✅ | 28 Nov 2026 | 8 Dec 2026 | GitHub integration, OIDC releases, worker, webhooks, dev and staging deployments, repository picker, connect your own repository from the UI (setup pull request, live checklist) | `v0.2.0` |
| 3 Approval engine ✅ | 8 Dec 2026 | 9 Dec 2026 | Approval gate, production dispatch, concurrency | `v0.3.0` |
| 4 Health and rollback ✅ | 9 Dec 2026 | 11 Dec 2026 | Verification, health checks, health URL test, rollback | `v0.4.0` |
| 5 AI assistant ✅ | 11 Dec 2026 | 17 Dec 2026 | Sanitized failure analysis, AI release notes | `v0.5.0` |
| 6 Delivery and polish (in progress) | 17 Dec 2026 | | Production Docker setup, self-hosting (clone, one command, finish setup in the browser), E2E tests, demo | `v1.0.0` |

Only real dates are recorded: a sprint starts when the previous one closes.

The full checklist is in the [project plan](docs/PROJECT_PLAN.md). Work is tracked in the Jira project `SCRUM`.

## Architecture

A modular monolith: one Next.js app, one FastAPI API, one PostgreSQL database and one worker process that shares the backend code. The API never makes outbound calls to GitHub, the AI provider or your health URLs: it writes state and a job in one transaction, and the worker does that work. (The one exception is fetching GitHub's public keys to verify a CI token.)

```mermaid
flowchart TB
    user([Team member / browser])
    proxy[Caddy · TLS<br/>one origin: / and /api]
    fe[Next.js frontend]
    be[FastAPI API<br/>policies · state machine · webhook and OIDC intake]
    db[(PostgreSQL<br/>state · jobs · audit)]
    worker[Worker<br/>jobs · sweeps · dispatch · health · AI]
    gh[GitHub Actions<br/>ci.yml · deploy.yml]
    ghcr[(GitHub Container Registry)]
    ai[AI provider<br/>optional]
    target[Your application<br/>dev · staging · production]

    user -->|HTTPS| proxy
    proxy --> fe
    proxy -->|/api| be
    be --> db
    worker --> db
    worker -->|workflow_dispatch · runs · logs| gh
    gh -->|workflow_run webhook · release registration| proxy
    gh -->|push image| ghcr
    gh -->|deploy by digest| target
    worker -->|HTTP health checks| target
    worker -->|sanitized logs, commit messages| ai
```

Details are in the [development lifecycle guide](docs/DEVELOPMENT_LIFECYCLE.md#5-system-architecture) and the [ADRs](docs/adr/).

## Features

- **Roles and workspace isolation:** Admin, Developer, Reviewer and Viewer, enforced by the API.
- **Members:** an Admin invites people with a one-time link, changes their role and removes them.
- **Applications and environments:** development, staging and production, each with its own policy (auto-deploy, approval, promotion order, rollback approval) and health check.
- **GitHub App integration:** connect a repository from the UI, with a setup pull request and a live connection checklist. CI registers releases with a GitHub OIDC token, so there is no shared secret.
- **Deployments by image digest:** tracked from request to result with a live timeline, searchable history, and one active deployment per environment.
- **Approval gate:** an approvals inbox, optional block on self-approval, expiry of open requests, and refusal of stale ones.
- **Health checks:** verification after each deploy, scheduled checks and history, behind an SSRF guard.
- **Rollback:** manual, to an earlier successful digest, as a new deployment.
- **Audit log and dashboard:** every state change is recorded; the dashboard shows what is deployed, what needs attention and what happened recently.
- **AI assistant (optional, read-only):** failure analysis from sanitized logs and release notes. It never approves, deploys or rolls back.
- **Self-hosting:** one install command, first-run setup and GitHub App creation in the browser, a system status page, backup and restore scripts, and optional Prometheus and Grafana monitoring.

## How it works

1. A CI workflow in the sample app (**TaskFlow**) builds an image and registers a **release**, identified by its image digest. The call is authenticated with a GitHub OIDC token, so no shared secret is involved.
2. ReleaseGuard deploys the release to **dev** and **staging** by dispatching one GitHub Actions workflow, `deploy.yml`, and tracks the run.
3. A production deployment needs an **approval** from a reviewer. The decision, the state change and the queued dispatch are recorded in one transaction, and only one deployment per environment can run at a time.
4. After a deploy, ReleaseGuard runs **HTTP health checks**. If the deployment turns out unhealthy, an authorized user starts a **rollback**: a new deployment of an earlier successful digest through the same workflow. History is never rewritten.
5. For failed deployments, an optional **AI assistant** explains the failure from sanitized logs. It is read-only and never approves, deploys or rolls back.

## Run it locally

This starts the development stack (database, API, worker and web UI, with hot reload). You need Docker with the Compose plugin, `git`, and ports 3000, 8000 and 5432 free. The commands are for a POSIX shell (bash). On Windows, run them in Git Bash (installed with Git for Windows), not in PowerShell or Command Prompt.

```bash
git clone https://github.com/hamdounisabri1/releaseguard
cd releaseguard
cp .env.example .env
```

In `.env`, set `POSTGRES_PASSWORD=postgres` (it ships empty, and must match the password in `DATABASE_URL`). Then:

```bash
mkdir -p ~/.releaseguard   # Linux only: the worker mounts this folder
docker compose -f infra/docker-compose.yml up -d --wait
```

The first start takes several minutes, because it installs the dependencies and migrates the database. Then open <http://localhost:3000> and sign in with one of the [demo accounts](#demo-credentials). The API documentation is at <http://localhost:8000/docs>.

You will see the TaskFlow application and its three environments, but no releases or deployments yet. Real deployments need a GitHub App ([GitHub App setup](docs/GITHUB_APP_SETUP.md)), and the AI assistant needs an API key in `.env`.

Stop it with `docker compose -f infra/docker-compose.yml down` (add `-v` to delete its data). To run the services outside Docker, or the tests, see the commands in [CLAUDE.md](CLAUDE.md#commands).

This stack and the [self-hosted install](#self-hosting) both read `.env` in the repository root, and `setup.sh` refuses an existing one, so use separate clones.

## Demo credentials

> **Local development only.** These accounts are created by the development seed. The seed refuses to run with `ENV=production`, and the production stack never runs it. Never use this password on a server others can reach.

Password for all four: `releaseguard-dev`

| Email | Role |
|---|---|
| `admin@example.com` | Admin |
| `developer@example.com` | Developer |
| `reviewer@example.com` | Reviewer |
| `viewer@example.com` | Viewer |

The seeded workspace blocks self-approval, so to try the approval gate, request as the developer and approve as the reviewer.

## Self-hosting

Install the production stack from a clone with one command: `./setup.sh --domain <host>` (or `./setup.sh` and answer `localhost`). It needs Docker with the Compose plugin and ports 80 and 443 free; see [infra/README.md](infra/README.md#one-command-install). The full walk-through, from the clone to a working GitHub App, is in [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md).

## Documentation

| Doc | Contents |
|---|---|
| [Development lifecycle guide](docs/DEVELOPMENT_LIFECYCLE.md) | Architecture, stack, data model, state machine, API, security, process |
| [ER diagram](docs/DEVELOPMENT_LIFECYCLE.md#71-entity-relationship-diagram) · [API docs](docs/DEVELOPMENT_LIFECYCLE.md#9-rest-api-surface) · [TaskFlow workflows](docs/DEVELOPMENT_LIFECYCLE.md#102-workflow-files-in-the-taskflow-repository) | The database schema, the REST API and its OpenAPI docs, and the dispatch contract with `deploy.yml` |
| [Project plan](docs/PROJECT_PLAN.md) | Sprints and their real dates, Task checklists, risks, MVP acceptance checklist |
| [Architecture review](docs/ARCHITECTURE_REVIEW.md) + [ADRs](docs/adr/) | Design review of 23 Nov 2026 and the decisions it produced |
| [Project specification (PDF)](docs/ReleaseGuard_Project_Specification.pdf) | The original spec |
| [Self-hosting guide](docs/SELF_HOSTING.md) | From a clone to a running installation: `./setup.sh`, first-run setup, the GitHub App, operating it |
| [Connect your repository](docs/CONNECT_YOUR_REPOSITORY.md) | What a repository needs (CI registration, `deploy.yml`, environments), with the setup pull request's rendered examples |
| [GitHub App setup](docs/GITHUB_APP_SETUP.md) | Registering the development and production GitHub Apps, verifying them, rotating keys |
| [VPS deploy runbook](docs/DEPLOY.md) | Bootstrapping the production instance, first-run setup, Create GitHub App |
| [Coverage report](docs/reports/coverage.md) · [Trivy report](docs/reports/trivy.md) | Test coverage and image vulnerability scan results (secrets and internal URLs removed) |
| [AI tooling](docs/AI_TOOLING.md) | Claude Code plugins, skills and MCP servers used here, and how to set them up |
| [CLAUDE.md](CLAUDE.md) + [.claude/rules/](.claude/rules/) | Project instructions and rules for Claude Code (security, backend, frontend, database, testing, CI, infra, AI) |
| [Pull request template](.github/pull_request_template.md) | What every PR must cover |

## Repository layout

```text
backend/        FastAPI API + worker code (app/worker/)
frontend/       Next.js web UI (App Router, shadcn/ui)
worker/         The worker's production Dockerfile
infra/          Docker Compose, Caddy reverse proxy, backup/restore scripts
.claude/        Claude Code config: rules, skills, hooks, agents, commands
.github/        PR template and workflows: ci.yml (checks), release.yml (tagged releases), nightly.yml (E2E)
docs/           Lifecycle guide, project plan, architecture review, ADRs, AI tooling, spec
setup.sh        One-command install
CLAUDE.md       Instructions for Claude Code
.env.example    Environment variables
.mcp.json       Project MCP servers (Jira)
```

The sample app **TaskFlow** lives in a separate repository: [hamdounisabri1/taskflow](https://github.com/hamdounisabri1/taskflow).

## Built with Claude Code

This project uses [Claude Code](https://claude.com/claude-code) with project-scoped tooling:

- **Plugins:** `github`, `context7`, `security-guidance`, `commit-commands`, `claude-md-management`
- **MCP servers:** `jira` (`mcp-atlassian`, Jira project `SCRUM`)
- **Skills:** `ui-ux-pro-max`, `webapp-testing`, `postgresql-table-design`, `postgresql-optimization`, `fastapi-templates`, `typescript-advanced-types`, `github-actions-hardening`, `multi-stage-dockerfile`, `jira-integration`, `to-tickets`, `system-design`, `architecture`, `project-progress` (own: full project status report), `graphify` (code knowledge graph, code pass only, in use since Sprint 4)
- **Hooks:** secret-file guard + gitleaks on commit, auto-format/lint after edits, a read/edit token budget for builder agents
- **Agents and commands:** `release-safety-reviewer`, `task-builder`, `/sprint-status`, `/sprint-plan`, `/new-adr`, `/lesson`, `/dod-check`, `/bulk`
- **Scripts:** `.claude/scripts/jira.py` (bulk Jira reads and transitions, many tickets per call; `tick` for plan checkboxes) `.claude/scripts/task.py` (start and finish a Task in one call each, publishing each closed sprint's GitHub release; refuses open blockers; saves and tracks the read-only `/bulk` plan) and `.claude/scripts/check.py` (the local gate, the review tier and the mechanical Definition of Done, one call each)

To set the tooling up after cloning, follow [Setup after cloning](docs/AI_TOOLING.md#setup-after-cloning): it covers the prerequisites, plugins, and the GitHub and Jira tokens (kept in your OS environment, never in the repo). [docs/AI_TOOLING.md](docs/AI_TOOLING.md) says what each tool does.
