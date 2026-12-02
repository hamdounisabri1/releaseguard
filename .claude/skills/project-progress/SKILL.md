---
name: project-progress
description: Full ReleaseGuard project progress report, the way a project manager reports to stakeholders - RAG status, progress by Tasks and size, real sprint dates, features delivered vs planned, tech stack, folder and codebase state, environments, quality gates, docs and decisions, risks and next steps. Use when the user asks for project progress, a status report, "where are we", a full report or a stakeholder update (not just the current sprint; /sprint-status covers that).
argument-hint: "[short | page]"
---

# Project progress report

A whole-project report, not a sprint board. It answers: **how far along are we, what works today, what is it built with, where does it run, what's left and what could stop us.** The project has no deadline (plan §3), so the report never measures against planned dates.

Arguments: none → the full report in the terminal. `short` → only section 1 (executive summary). `page` → the full report, then also publish it as a private artifact page with a progress chart (see "Page mode").

## 1. Gather facts (two calls, in parallel)

```bash
py -3 .claude/skills/project-progress/scripts/collect.py          # JSON: plan, progress and real sprint dates, code, envs, docs, git, PRs, CI
py -3 .claude/scripts/jira.py brief --open --short                # live Jira status of the active sprint's open Tasks
```

- The collector is read-only and stdlib-only. It reads tracked files only, prints `.env.example` variable **names** only, and never reads `.env` or key files. Add `--no-network` if `gh` is unavailable, and `--today YYYY-MM-DD` to report as of another day.
- If `jira.py` fails, try the `jira` MCP server (`jira_search`, `project = SCRUM AND statusCategory != Done`). If that fails too, say so in one line and use the plan's checkboxes.
- For the feature and environment sections, read `docs/DEVELOPMENT_LIFECYCLE.md` only where the JSON isn't enough (deploy environments dev/staging/prod, the VPS target). Don't re-read the whole guide.

**Never invent** ticket keys, numbers, dates or versions. Every figure comes from the JSON, Jira or a file you read. If something is unknown, write "unknown" and where it would come from.

## 2. How the numbers work (explain them only if asked)

- **Progress:** Tasks done / total, and size done / total (the hours next to each ticked checkbox in `PROJECT_PLAN.md`). Sizes describe the work; they are not a schedule.
- **Sprint dates:** only the real Started and Closed dates from plan §3. A sprint is closed, active (started, not closed) or waiting. `days_running` counts calendar days from its start to its close (or today).
- **Pace (information only):** size done per calendar day a sprint ran, and the average over closed sprints. Never turn it into a forecast date or a deadline.
- **RAG:** 🟢 green when CI on `main` is green, nothing is blocked and no risk has triggered. 🟡 amber when a Task is blocked, a risk shows its early signal, or the active sprint has no merged PR in the last 3 days. 🔴 red when CI on `main` is red, or a non-negotiable (plan §6) is at risk. Say why.
- **Scope change:** Tasks above the up-front range SCRUM-18…109 (for example SCRUM-110, 113…137) were added after planning. List them with their sizes.

## 3. Report template

Write for a stakeholder who knows the project's goal but not the code. Use short sections, tables over prose, and no filler. Put the as-of date and time in the title line.

```
# ReleaseGuard progress, <Day DD Mon YYYY HH:MM>

## 1. Executive summary
<RAG emoji + word> · <done>/<total> Tasks · <percent>% by size (<done> of <total> h) · Sprint <n> active since <Started> · day <n> since the project started
2–4 bullets: the headline, the biggest win since the last report, the top risk with its trigger, any decision needed from the user.

## 2. Sprints
Table per sprint: sprint · started · closed · days running · Tasks done/total · size done/total · state (✅ closed / 🔵 active / ⏳ waiting) · tag.
Pace (information only): size done per day for each closed sprint and the active one; no forecast dates.

## 3. Sprint goals
Table: sprint · goal (the plan's **Goal:** line) · definition of done met? (✅ / 🔵 / ⏳).

## 4. Features
Group by Epic (one row per sprint theme). Columns: feature · status (✅ delivered / 🔵 in progress / ⏳ planned / ✂️ cut) · evidence.
Evidence = endpoints, pages or Task keys that prove it. Then the MVP acceptance checklist (§7 of the plan) as x/10 with each item's state.

## 5. Tech stack
Table: layer (backend, data, frontend, worker, infra/runtime, CI/CD, security tooling, AI) · technology and version · status (in use / planned in S<n>).
Versions from the JSON (pyproject, package.json, .python-version, pnpm pin); planned items from CLAUDE.md "Architecture" and the plan.

## 6. Codebase and folders
Table from `structure`: folder · state (active / placeholder / missing) · files · lines · what lives there.
Then: API routes (count + grouped list), database tables and migrations, services, frontend pages and component counts, test files and test function count.

## 7. Environments
- **Development:** local stack (compose file present or not, which services), `.env.example` variables (names only, grouped: app, database, frontend, GitHub, AI…).
- **CI:** workflows and their jobs, latest `main` run (status, link), pre-commit hooks, branch protection.
- **Deploy targets for TaskFlow:** dev / staging / prod and their policies (auto-deploy, promote, approval).
- **Production (ReleaseGuard itself):** VPS, Caddy, TLS, backups. State what exists versus what's planned for S6.

## 8. Quality and security
Tests (backend and frontend), CI gates, security controls delivered so far (CSRF Origin check, sessions, RBAC, workspace scoping, append-only audit…) versus still to come (webhook HMAC, OIDC, SSRF guard, Trivy). Open bugs (`type:bug` Tasks), if any.

## 9. Docs and decisions
ADRs (number and title), retros, main docs, the Claude Code tooling count (rules, skills, commands, agents).

## 10. Risks, issues and scope
Table: risk · early signal · triggered? (✅ no / ⚠️ watch / 🔴 yes) · response. Non-negotiables at risk, if any. Scope changes since planning.

## 11. Next
Today's Tasks (Jira `today` label and the plan's Today block), what's next in the following sprint, and blockers. Repository activity: commits on main per day, merged PRs, open PRs, tags.
```

`short` mode: only section 1, at most 6 lines.

## 4. Page mode (`page`)

After the terminal report, publish the same content as a private artifact page. Follow the Artifact tool's rules: run its `quickstart` with intent `other`, load the skills it asks for (`artifact-design`, and `dataviz` for the progress chart: size done vs total per sprint, stacked bars, with the real sprint dates as labels; no planned-date line). Write the HTML to the session scratchpad, never into the repo. Then give the link. Republishing later from the same file path keeps the same URL.

## 5. Rules

- Read-only. Don't create, edit or transition Jira tickets, and don't edit the plan. If the report reveals drift (a Done Task with an unticked box, or the reverse), report it and suggest the fix.
- The "Today" block in `PROJECT_PLAN.md` may be an uncommitted edit on `main` (`git-workflow.md`). That's expected, not drift.
- Don't paste the JSON. Summarize it.
- If the collector breaks because the plan's format changed, fix `scripts/collect.py` and its tests (`uv run --no-project --with pytest pytest .claude/skills/project-progress/scripts`) in a PR, rather than working around it.
