# ReleaseGuard

**Deployment approval and rollback manager** for small teams.
Next.js · FastAPI · PostgreSQL · Docker · GitHub Actions · AI-assisted failure analysis

ReleaseGuard is not a CI/CD engine. GitHub Actions builds and deploys. ReleaseGuard decides whether a release may proceed, records every approval, triggers the approved workflows, verifies health and coordinates rollback to a known-good image digest.

> 🚧 **Status: Sprint 6 in progress.** Sprints 1 to 5 are done: sign-in, roles and workspace isolation, applications and environments, release registration from CI, the worker, deployment tracking with a live timeline, the GitHub integration, connecting your own repository from the UI, the approval gate (approvals inbox, environment policy, cancel, idempotent requests and the audit log), health checks and rollback (SSRF-guarded health checks, verification, the health URL test, health history and rollback to an earlier digest), and the read-only AI assistant (failure analysis from sanitized logs and AI release notes). Sprint 6 (production delivery, self-hosting and polish) is under way. There is no deadline: each sprint runs until its Tasks are done, and the MVP `v1.0.0` ships when Sprint 6 closes.

## How it works

1. A CI workflow in the sample app (**TaskFlow**) builds an image and registers a **release**, identified by its image digest. The call is authenticated with a GitHub OIDC token, so no shared secret is involved.
2. ReleaseGuard deploys the release to **dev** and **staging** by dispatching one GitHub Actions workflow, `deploy.yml`, and tracks the run.
3. A production deployment needs an **approval** from a reviewer. The decision, the state change and the queued dispatch are recorded in one transaction, and only one deployment per environment can run at a time.
4. After a deploy, ReleaseGuard runs **HTTP health checks**. If the deployment turns out unhealthy, an authorized user starts a **rollback**: a new deployment of an earlier successful digest through the same workflow. History is never rewritten.
5. For failed deployments, an optional **AI assistant** explains the failure from sanitized logs. It is read-only and never approves, deploys or rolls back.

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

## Documentation

| Doc | Contents |
|---|---|
| [Development lifecycle guide](docs/DEVELOPMENT_LIFECYCLE.md) | Architecture, stack, data model, state machine, API, security, process |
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
backend/        FastAPI API + shared worker code
frontend/       Next.js web UI (App Router, shadcn/ui)
worker/         Worker entrypoint and container (Sprint 2)
infra/          Docker Compose, Caddy reverse proxy, backup/restore scripts
.claude/        Claude Code config: rules, skills, hooks, agents, commands
.github/        PR template and workflows: ci.yml (checks), release.yml (tagged releases), nightly.yml (E2E)
docs/           Lifecycle guide, project plan, architecture review, ADRs, AI tooling, spec
CLAUDE.md       Instructions for Claude Code
.env.example    Environment variables (filled in as they are introduced)
.mcp.json       Project MCP servers (Jira)
```

`backend/` (API and the worker's code) and `frontend/` (app shell, SCRUM-26) hold code, `infra/` the local compose stack; `worker/` holds a README placeholder that describe their planned layout ([guide §5.6](docs/DEVELOPMENT_LIFECYCLE.md#56-repository-layout)). The sample app **TaskFlow** lives in a separate repository: [hamdounisabri1/taskflow](https://github.com/hamdounisabri1/taskflow).

## Getting started

Install the production stack from a clone with one command: `./setup.sh --domain <host>` (or `./setup.sh` and answer `localhost`). It needs Docker with the Compose plugin; see [infra/README.md](infra/README.md#one-command-install). The full walk-through, from the clone to a working GitHub App, is in [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md).

The backend skeleton and the frontend shell run locally (commands in [CLAUDE.md](CLAUDE.md#commands)). To work on the project with Claude Code, follow [Setup after cloning](docs/AI_TOOLING.md#setup-after-cloning): it covers the prerequisites, plugins, and the GitHub and Jira tokens (kept in your OS environment, never in the repo). Commands still marked `(planned)` there are verified as their Tasks land.

## Built with Claude Code

This project uses [Claude Code](https://claude.com/claude-code) with project-scoped tooling:

- **Plugins:** `github`, `context7`, `security-guidance`, `commit-commands`, `claude-md-management`
- **MCP servers:** `jira` (`mcp-atlassian`, Jira project `SCRUM`)
- **Skills:** `ui-ux-pro-max`, `webapp-testing`, `postgresql-table-design`, `postgresql-optimization`, `fastapi-templates`, `typescript-advanced-types`, `github-actions-hardening`, `multi-stage-dockerfile`, `jira-integration`, `to-tickets`, `system-design`, `architecture`, `project-progress` (own: full project status report), `graphify` (code knowledge graph, code pass only, in use since Sprint 4)
- **Hooks:** secret-file guard + gitleaks on commit, auto-format/lint after edits, a read/edit token budget for builder agents
- **Agents and commands:** `release-safety-reviewer`, `task-builder`, `/sprint-status`, `/sprint-plan`, `/new-adr`, `/lesson`, `/dod-check`, `/bulk`
- **Scripts:** `.claude/scripts/jira.py` (bulk Jira reads and transitions, many tickets per call; `tick` for plan checkboxes) `.claude/scripts/task.py` (start and finish a Task in one call each, publishing each closed sprint's GitHub release; refuses open blockers; saves and tracks the read-only `/bulk` plan) and `.claude/scripts/check.py` (the local gate, the review tier and the mechanical Definition of Done, one call each)

See [docs/AI_TOOLING.md](docs/AI_TOOLING.md) for what each one does and how to set them up after cloning.
