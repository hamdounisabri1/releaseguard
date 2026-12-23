# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

ReleaseGuard is a **deployment approval and rollback manager** for small teams. It is **not** a CI/CD engine. GitHub Actions builds and deploys. ReleaseGuard decides whether a release may proceed, records every decision, dispatches approved workflows, verifies health over HTTP and coordinates rollback to an earlier image **digest**.

- **Status:** early build. The code lives in `backend/` (FastAPI, plus the worker in `backend/app/worker/`, run as its own process), `frontend/` (Next.js 16, shadcn/ui) and `infra/` (local compose stack); `worker/` holds the worker's production Dockerfile (context `backend/`). **Current sprint: 6, DevOps delivery and polish → `v1.0.0`, Epic SCRUM-17 (Tasks SCRUM-93…109, 127…137, 143…149), started Thu 17 Dec 2026.** No deadline: a sprint runs until its Tasks are Done and the next starts at once; only real start and close dates are tracked (plan §3). Tasks are sized ≤ 2 h. Claude updates this line when a sprint closes. Today's Tasks and the schedule are in the "Today" block of [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) §5.
- **Source of truth:** [docs/DEVELOPMENT_LIFECYCLE.md](docs/DEVELOPMENT_LIFECYCLE.md) covers architecture, data model, state machine, API, security and process. The original spec is [docs/ReleaseGuard_Project_Specification.pdf](docs/ReleaseGuard_Project_Specification.pdf).
- **Two repositories:** `releaseguard` (this repo, the platform) and `taskflow` ([hamdounisabri1/taskflow](https://github.com/hamdounisabri1/taskflow), a separate, small, public sample app with two workflows: `ci.yml`, which registers each release through GitHub OIDC, and `deploy.yml`, which ReleaseGuard dispatches for every environment and for rollback). The demo depends on both.
- **Team:** one full-stack developer. Prefer vertical slices that can be demoed at the end of each sprint over horizontal layers.
- **Work tracking:**
  - Jira project **`SCRUM`** is the only tracker, through `py -3 .claude/scripts/jira.py` first.
  - Each Task follows the **Task lifecycle in [git-workflow.md](.claude/rules/git-workflow.md)**: plan mode → `task.py start` → build → review by tier → `jira.py tick` → PR, opened without asking → **the user merges by hand; Claude never merges** → `task.py finish`.
  - Every run, one Task or several → `/bulk` (one fresh `task-builder` agent per Task, from a read-only saved plan; approve the plan with "clear context"; one session per run). **A run is uninterrupted:** it stops only at the open PR or for a decision that is the user's.
  - Daily planning, bugs and sprint close are in [jira-workflow.md](.claude/rules/jira-workflow.md), which you read at the day's first session.
  - `/sprint-status` shows the board, and `/project-progress` gives the full report.

## Commands

> Lines marked `(planned)` don't work yet; verify each one, and drop its marker, when the Task that adds it lands. The other backend lines are verified (SCRUM-18…25).

```bash
# Git hooks (gitleaks, Ruff, ESLint, Prettier); once per clone, then they run on every commit
uv tool install pre-commit && pre-commit install
pre-commit run --all-files                                    # every hook on the whole repo (gitleaks still scans only staged changes)

# Local stack (SCRUM-32; settings from the repo-root .env, which needs POSTGRES_PASSWORD; all ports on 127.0.0.1)
docker compose -f infra/docker-compose.yml up -d db                # Postgres 17 only (creates releaseguard + releaseguard_test)
docker compose -f infra/docker-compose.yml up -d --wait            # db + backend (migrates + seeds, :8000) + worker + frontend (:3000); hot reload except the worker
docker compose -f infra/docker-compose.yml up -d --force-recreate backend worker   # after editing .env (restart keeps the old values)
docker compose -f infra/docker-compose.yml down                    # stop (add -v to drop the data volumes)
GRAFANA_ADMIN_PASSWORD=<pw> docker compose -f infra/docker-compose.yml -f infra/docker-compose.monitoring.yml up -d --wait   # + Prometheus and Grafana (:3001), scraping the private /metrics (SCRUM-98; VPS: infra/README.md § Monitoring)
./setup.sh [--domain d]   # one-command install from a clone (SCRUM-132): checks Docker, writes .env with random secrets (refuses an existing one), starts the stack, prints https://<d>/setup
docker compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait   # production stack (SCRUM-94): Caddy on https://$SITE_DOMAIN, migrate one-shot, db internal only; .env chmod 600, ENV=production; health: curl -fsS https://$SITE_DOMAIN/healthz
infra/scripts/backup.sh [--local-only] [--dest D]   # pg_dump of the prod db, 7 daily + 4 weekly, off-host copy to $BACKUP_OFFHOST_DEST (SCRUM-97)
infra/scripts/restore.sh <dump>                     # restore into a scratch container, alembic current + row counts (never touches the live db)
docker build -t releaseguard-backend backend && docker build -f worker/Dockerfile -t releaseguard-worker backend && docker build -t releaseguard-frontend frontend   # production images (SCRUM-93); CI scans them with Trivy in the `images` job

# Backend (Python 3.12+, uv). Run from backend/; `uv run` uses the project venv.
# Settings come from env vars or the repo-root .env; SITE_ORIGIN is required, and ENV defaults to production (set ENV=local).
cd backend && uv sync                                              # Python 3.12 is pinned in .python-version
uv run alembic upgrade head && uv run python -m app.scripts.seed   # migrate + idempotent seed (workspace acme, 4 users, TaskFlow; refuses ENV=production)
uv run uvicorn app.main:app --reload --no-proxy-headers           # http://localhost:8000/docs (proxy trust is TRUSTED_PROXIES' job); on an empty database it prints the first-run setup token once on stderr (SCRUM-129)
uv run python -m app.worker                                        # worker: job loop + sweeps (Ctrl+C stops it)
uv run pytest                                                      # all tests; needs Postgres at TEST_DATABASE_URL (default postgres:postgres@127.0.0.1:5432/releaseguard_test), rebuilt by the migrations each run
uv run pytest --cov=app --cov-report=term                          # same, with coverage (CI uploads coverage.xml; reports in docs/reports/)
uv run pytest tests/path/test_file.py::test_name                   # single test
RG_UPDATE_GOLDEN=1 uv run pytest tests/test_setup_templates.py   # regenerate the setup PR golden files (only on purpose)
uv run ruff check . && uv run ruff format --check . && uv run mypy app tests   # lint + types
uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head && uv run alembic check   # migration gate (DATABASE_URL)

# Frontend (Node 22 LTS, pnpm 10 pinned in package.json: `corepack install -g pnpm@10.34.9` once; corepack can't run pnpm 12 yet)
cd frontend && pnpm install && pnpm dev                       # http://localhost:3000 (/ redirects to /dashboard)
pnpm lint && pnpm typecheck && pnpm build                     # typecheck = next typegen + tsc --noEmit
pnpm format:check                                             # Prettier (pnpm format to fix)
pnpm test                                                     # Vitest unit tests
pnpm test --coverage                                          # with v8 coverage (text-summary, json-summary, html in frontend/coverage, git-ignored)
bash ../infra/e2e/run.sh                                      # Playwright E2E on its own compose stack, removed afterwards (SCRUM-103); once: pnpm exec playwright install chromium
pnpm api:types                                                # regenerate types/api.ts from the running backend (OPENAPI_URL, or a file path argument)
cd backend && uv run python -m app.scripts.export_openapi ../openapi.json   # OpenAPI document without a server (CI drift check)
pnpm dlx shadcn@latest add <component>                        # new shadcn/ui primitive into components/ui/
uv run --no-project --with pytest pytest .claude/hooks .claude/scripts .claude/skills/project-progress/scripts infra/tests   # tests for the hooks, jira.py, task.py, check.py, the progress collector and setup.sh
py -3 .claude/skills/project-progress/scripts/collect.py      # facts for /project-progress as JSON (read-only; --no-network skips gh, --today YYYY-MM-DD)
graphify update . && graphify path "<A>" "<B>"                # (Sprint 4+ only, maintenance.md §4) rebuild the code graph and trace how two things connect

# Task lifecycle (git-workflow.md); Jira creds from JIRA_URL/JIRA_EMAIL/JIRA_API_TOKEN; writes take --dry-run
py -3 .claude/scripts/jira.py brief <keys> | --open --short | --last N   # status, plan estimate, blockers, acceptance criteria
py -3 .claude/scripts/task.py start <keys> --branch <b> --comment "<plan>" # refuse open blockers, pull main, branch, commit Today edit, In Progress (bulk: + --plan <file>, linted: Reuse: line, ≤ 8 code files, no opus; [--allow-large] [--allow-opus])
py -3 .claude/scripts/task.py status                                      # saved bulk plan: done | next | remaining (Bulk-Task trailers)
py -3 .claude/scripts/check.py gate [--only backend,frontend,…]           # the checks above for the changed areas, in one call (one line per check)
py -3 .claude/scripts/check.py tier                                       # review tier, reviews to run, /security-review yes|no
py -3 .claude/scripts/check.py dod                                        # mechanical Definition of Done as the PR checklist ([?] = judge)
py -3 .claude/scripts/jira.py tick <keys>                                 # tick plan checkbox + "Done today" (local, no Jira)
py -3 .claude/scripts/task.py finish                                      # after the user merged: Done, pull main, remove its worktree, branch -D, sprint-close, delete saved plan, release
py -3 .claude/scripts/task.py release                                     # GitHub release for every closed sprint that has none (finish runs it)
py -3 .claude/scripts/jira.py today <keys> | start | done | sprint-close  # the single steps
```

Local GitHub webhooks (smee) are in [docs/GITHUB_APP_SETUP.md](docs/GITHUB_APP_SETUP.md), and the repo settings script (`infra/github/setup-repo.sh`) is in [infra/README.md](infra/README.md).

**Windows dev machine:** both PowerShell 7 and Git Bash work; use the syntax of the shell you're in. If `python` opens the Microsoft Store stub, use `py -3`. `jq` isn't installed; parse JSON with Python.

CI gates that block a merge ([`.github/workflows/ci.yml`](.github/workflows/ci.yml), required on `main` by the `ci-required` ruleset): **backend** (Ruff, mypy, Alembic up/down/up + `alembic check`, pytest on a Postgres 17 service, the `/metrics` privacy tests), **frontend** (ESLint, `tsc`, Prettier, Vitest, `next build`), **api-types** (`types/api.ts` matches the backend OpenAPI), **gitleaks** (full history). A `v*` tag runs [`release.yml`](.github/workflows/release.yml) (SCRUM-96): build, Trivy (`--severity HIGH,CRITICAL --exit-code 1`), push to GHCR, SSH deploy through the forced command `infra/scripts/deploy.sh`, `/healthz` smoke test (setup: `infra/README.md` § Release). [`nightly.yml`](.github/workflows/nightly.yml) (SCRUM-137) runs the Playwright E2E (`bash infra/e2e/run.sh`, also the local command) daily, by hand, on pushes to `main` and on PRs that touch what it covers; it isn't a required check.

## Architecture (big picture)

A **modular monolith**: one Next.js app, one FastAPI backend, one PostgreSQL database, and one worker process that shares the backend code. There's no Redis or message broker in v1. The design was reviewed on 23 Nov 2026: see [docs/ARCHITECTURE_REVIEW.md](docs/ARCHITECTURE_REVIEW.md) and ADRs [0001–0009](docs/adr/).

- **Layering:** route (thin, Pydantic in and out) → **service** (permissions, rules, transitions, transactions) → repository (data access only) → DB. **The API process never calls GitHub, the LLM or health URLs.** It writes state plus a job in one transaction; the worker does all outbound I/O.
- **Deployment status is a state machine** owned by `deployment_service` alone: `ALLOWED_TRANSITIONS` plus `transition()`, which writes a `deployment_events` row and an audit entry and enqueues the follow-up job. No other code sets `status`. States: `awaiting_approval`, `queued`, `deploying`, `verifying` (active), then `succeeded`, `failed`, `unhealthy`, `rejected`, `expired`, `cancelled` (terminal). Every non-terminal state has an owner and a timeout (guide §8).
- **Release ≠ deployment.** A release is an immutable build, identified by its **image digest**. A deployment is one attempt to put a release into one environment. Approval decisions, the frozen policy and the rollback link (`rollback_of_deployment_id`) live **on the deployment**. A rollback is a **new** deployment (`operation_type=rollback`). History is never rewritten; `audit_logs` and `deployment_events` are append-only.
- **One active deployment per environment**, enforced by a partial unique index on `deployments(environment_id)` for `queued/deploying/verifying` (violation → 409). No advisory locks.
- **Approval gate:** inserting the decision, moving to `queued` and inserting the dispatch job happen in **one transaction**. Requests are refused when expired, stale (the environment changed since the request) or self-approved under `block_self_approval`.
- **GitHub integration:** a GitHub App (Actions RW, Contents RW, Pull requests RW, Workflows RW, Metadata R; `workflow_run` events only; the write permissions are used only by the setup-PR job's repository-scoped token, SCRUM-119, enforced in code, ADR-0008). The worker dispatches `deploy.yml` with exactly `release_id`, `image_digest`, `environment` and `deployment_id` (REST API `2026-03-10`, which returns the run's id and URL), then stores the run id. Webhook events are matched by repo, workflow and `run-name: deploy-<deployment_id>`. A reconcile sweep recovers lost webhooks. An installation is linked only after the worker checks, with a one-time user token from OAuth during installation, that the Admin can access it (`GET /user/installations`, SCRUM-113). CI registers releases at `POST /releases/ci` with a **GitHub OIDC token** bound to the repository id, workflow and SHA.
- **Worker:** one async loop over a Postgres `jobs` table (`FOR UPDATE SKIP LOCKED`), which is also the outbox, plus sweeps for approval expiry, run reconciliation, due health checks and retention. A heartbeat task of its own (every 15 s, plus a GitHub reachability check every 5 min) records the worker's state in `worker_heartbeats`. No APScheduler.
- **AI** is isolated behind `AIService`, runs only as worker jobs, and is **read-only**. It never approves, dispatches or rolls back. A deployment never waits on AI.
- **Tenancy:** every tenant table has `workspace_id` (with composite FKs), and every query is scoped to the caller's workspace (404 for another workspace; see `security.md`). `instance_settings` and `setup_tokens` are instance-level (no `workspace_id`, ADR-0009).
- **Browser security:** one origin through Caddy (`/` and `/api`), server-side sessions, `SameSite=Lax`, and an Origin check on unsafe methods. Health URLs go through an SSRF guard.

## Rules folder: `.claude/rules/`

Detailed rules live in their own files so this file stays short. Files with a `paths:` frontmatter load **only** when a matching file is read. The rest always load.

**Before creating files in an area that has no matching file yet** (for example scaffolding `backend/` or `frontend/` for the first time), Read the matching rules file explicitly, because path-scoped rules can't load for files that don't exist yet.

| File | Covers | Loads |
|---|---|---|
| [maintenance.md](.claude/rules/maintenance.md) | Committing new tools, keeping `.md` files current, regression tests and lessons, deferred tools (graphify from Sprint 4) | Always |
| [security.md](.claude/rules/security.md) | Auth, RBAC, secrets, webhooks, deployment safety | Always |
| [git-workflow.md](.claude/rules/git-workflow.md) | Branches, commits, PRs, Definition of Done, ADRs | Always |
| [jira-workflow.md](.claude/rules/jira-workflow.md) | Claude as project manager: up-front sprint planning, daily plan, tickets, auto-Done, bugs, sprint end | `docs/PROJECT_PLAN.md`, `docs/retros/**`, or read explicitly |
| [backend.md](.claude/rules/backend.md) | FastAPI layering, services, transactions, state machine, API conventions, worker | `backend/**`, `worker/**` |
| [database.md](.claude/rules/database.md) | SQLAlchemy models, Alembic migrations, constraints | models, repositories, migrations |
| [frontend.md](.claude/rules/frontend.md) | Next.js, data fetching, UI states, status vocabulary | `frontend/**` |
| [testing.md](.claude/rules/testing.md) | Test layers, fixtures, mocking, required failure paths | test and spec files, Playwright |
| [github-actions.md](.claude/rules/github-actions.md) | Workflows, dispatch contract, GitHub App | `.github/**`, backend `services/github*`, `api/v1/github*` |
| [infra.md](.claude/rules/infra.md) | Docker, Compose, Caddy, VPS deploy, backups | `infra/**`, Dockerfiles, compose files |
| [ai.md](.claude/rules/ai.md) | `AIService`, log sanitizing, prompt-injection safety, output schema | `services/ai*`, `schemas/ai*`, AI worker jobs |

## Automation and tooling

Hooks, permissions, agents, commands and scripts are listed in [docs/AI_TOOLING.md](docs/AI_TOOLING.md#hooks-agents-and-commands). Two of them guard the process:
- `pre_bash.py` blocks reading secret files, pushes from merged branches and merges from the shell.
- `settings.json` denies merging PRs and asks before `git push`.

Use the project skills when they fit instead of working from memory. These have project-specific notes:

| When you are… | Use |
|---|---|
| Changing any UI · checking it in a browser | `ui-ux-pro-max` · `webapp-testing` (Windows note in `frontend.md`) |
| Designing tables or migrations · Postgres features and tuning | `postgresql-table-design` · `postgresql-optimization` |
| FastAPI dependencies, errors, async (**not** auth or layout: `security.md`, `backend.md`) | `fastapi-templates` |
| Any `.github/workflows/*.yml` · any Dockerfile | `github-actions-hardening` · `multi-stage-dockerfile` |
| Coding against a library API (Next.js, FastAPI, SQLAlchemy, Alembic, Pydantic, TanStack Query, shadcn/ui, GitHub REST) | `context7` |
| A new component, API, data model or service boundary | `system-design` / `architecture` (they inform; the guide stays the source of truth), then `/new-adr` |
| Planning sprints up front | `/to-tickets` (Jira configuration in [docs/JIRA_PLANNING.md](docs/JIRA_PLANNING.md)) |
| **From Sprint 4 only:** a flow across 3 or more modules, or an "only X does Y" invariant | `graphify` (code pass only; `maintenance.md` §4) |
| AI provider code · updating this file after a session | `claude-api` (see `ai.md`) · `claude-md-management` |
| Reviewing before the push | By tier: `git-workflow.md` § Pull requests and review tiers |

## Keep the docs in sync: mandatory

Every change that adds or alters project knowledge updates the matching doc **in the same change**. Don't defer it.

| When you add or change… | Also update |
|---|---|
| A rule or convention | The matching file in `.claude/rules/` (create one if none fits) **and** the rules table above |
| A plugin, skill, MCP server, hook, agent or command | [docs/AI_TOOLING.md](docs/AI_TOOLING.md), the tables above, the README "Built with Claude Code" list, and `skills-lock.json` / `.claude/settings.json` / `.mcp.json` |
| A command, script or tool in the dev loop | The **Commands** section above |
| An application environment variable | `.env.example` and guide §14.6 |
| An architectural decision | A new ADR via `/new-adr`; update the Architecture section above if the big picture changes |
| Scope, dates or sprint tasks | [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) (a finished Task's tick: `jira.py tick`, in its own PR) and the "Current sprint" line above |
| A sprint closes or starts | `jira-workflow.md` §4: README banner and roadmap, the "Current sprint" line, retro, and after the close PR merges the `v0.N.0` GitHub release, which `task.py finish` publishes |
| The data model, API, state machine or security model | The matching section of [docs/DEVELOPMENT_LIFECYCLE.md](docs/DEVELOPMENT_LIFECYCLE.md) |

When something here turns out to be wrong (for example a planned command), fix it rather than working around it. Details, and the rules for regression tests and lessons, are in [maintenance.md](.claude/rules/maintenance.md).
