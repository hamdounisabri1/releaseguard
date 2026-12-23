# AI Tooling: Claude Code Plugins, Skills, MCP Servers and Automation

ReleaseGuard is built with [Claude Code](https://claude.com/claude-code). This page lists the plugins, skills, MCP servers, hooks, agents and commands the project uses, what each one is for, and how to set them up after cloning.

Everything here is **project-scoped**. It is configured inside this repository and does not change your global Claude Code setup.

| What | Where it lives | Committed? |
|---|---|:-:|
| Project instructions for Claude | [`CLAUDE.md`](../CLAUDE.md) (short: overview, commands, architecture, index) | ✅ |
| Detailed rules | [`.claude/rules/`](../.claude/rules/). Three always load (`maintenance`, `security`, `git-workflow`); the rest (`jira-workflow`, `backend`, `database`, `frontend`, `testing`, `github-actions`, `infra`, `ai`) are path-scoped and load only for matching files. Reference material that would otherwise sit in an always-loaded file lives in `docs/`, where it's read only on demand: Jira planning in [`JIRA_PLANNING.md`](JIRA_PLANNING.md), and the graphify rules and tool checklists on this page | ✅ |
| Plugins, permissions and hooks | [`.claude/settings.json`](../.claude/settings.json) | ✅ |
| Hook scripts | [`.claude/hooks/`](../.claude/hooks/) | ✅ |
| Subagents | [`.claude/agents/`](../.claude/agents/) | ✅ |
| Slash commands | [`.claude/commands/`](../.claude/commands/) | ✅ |
| MCP servers (besides plugin ones) | [`.mcp.json`](../.mcp.json) | ✅ |
| Skills | [`.claude/skills/`](../.claude/skills/) | ✅ |
| Skill versions (source repo + commit + hash) | [`skills-lock.json`](../skills-lock.json) | ✅ |
| Personal overrides | `.claude/settings.local.json` | ❌ git-ignored |
| Tokens and secrets | Your OS user environment variables (GitHub and Jira tokens) | ❌ never |

---

## Plugins

All plugins come from the official marketplace, `claude-plugins-official`.

| Plugin | What it does | Used for in ReleaseGuard |
|---|---|---|
| **github** | GitHub MCP server: issues, pull requests, repositories, Actions | PRs, repos, checking GitHub Actions runs (TaskFlow workflows). Destructive tools are denied or need approval in `settings.json` |
| **context7** | Up-to-date, version-specific library documentation | Current docs for Next.js, FastAPI, SQLAlchemy 2.0, Alembic, Pydantic |
| **security-guidance** | Works **passively**: flags security problems while code is written (injection, XSS, SSRF, hard-coded secrets and more). Nothing to invoke | Webhook signature checks, RBAC, approval logic, token handling |
| **commit-commands** | Commit, push and open-PR commands | Conventional Commits and the rebase-merge PR flow |
| **claude-md-management** | Audits and updates `CLAUDE.md` | Keeping project instructions current as the code grows |

## MCP servers (`.mcp.json`)

| Server | What it does | Used for in ReleaseGuard |
|---|---|---|
| **jira** | [`mcp-atlassian`](https://github.com/sooperset/mcp-atlassian) `0.21.0`, run locally with `uvx` (stdio). Credentials come from your environment through `${VAR}` expansion; none are in the file. Limited to project `SCRUM` via `JIRA_PROJECTS_FILTER` | Jira project `SCRUM`: creating issues, links and sprints (`jira_*` tools; see `jira-workflow.md`). Routine reads and transitions go through `.claude/scripts/jira.py` first; this server is the fallback |

## Skills

| Skill | Source | License | Used for in ReleaseGuard |
|---|---|---|---|
| **ui-ux-pro-max** | [nextlevelbuilder/ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | MIT | UI/UX guidance for every screen: styles, palettes, typography, accessibility, Next.js and shadcn/ui rules |
| **webapp-testing** | [anthropics/skills](https://github.com/anthropics/skills/tree/main/skills/webapp-testing) | Apache-2.0 | Driving the running app with Playwright: verifying sprint demos, screenshots, E2E checks |
| **postgresql-table-design** | [wshobson/agents](https://github.com/wshobson/agents) | MIT | Designing the Postgres schema and Alembic migrations: data types, constraints, indexes |
| **postgresql-optimization** | [github/awesome-copilot](https://github.com/github/awesome-copilot) | MIT | Postgres-specific features and tuning: JSONB, indexes, the `FOR UPDATE SKIP LOCKED` jobs table, the partial unique index for one active deployment per environment |
| **fastapi-templates** | [wshobson/agents](https://github.com/wshobson/agents) | MIT | Async patterns, dependency injection and error handling. **Not** for auth (it teaches JWT; this project uses server-side sessions) or folder layout (see `backend.md`) |
| **typescript-advanced-types** | [wshobson/agents](https://github.com/wshobson/agents) | MIT | Type-safe API clients, status unions and generics in the Next.js frontend |
| **github-actions-hardening** | [github/awesome-copilot](https://github.com/github/awesome-copilot) | MIT | Security review of the `ci.yml` and deploy/rollback workflows: injection, token permissions, SHA pinning |
| **jira-integration** | [affaan-m/ECC](https://github.com/affaan-m/ECC) | MIT | Background reference for Jira concepts (JQL, transitions). Use the **jira** MCP server for actual calls (note: its setup example passes `JIRA_EMAIL`, but `mcp-atlassian` needs `JIRA_USERNAME`; `.mcp.json` maps it): the skill's REST examples need `jq` and use the retired `/rest/api/3/search` endpoint |
| **multi-stage-dockerfile** | [github/awesome-copilot](https://github.com/github/awesome-copilot) | MIT | Small, safe multi-stage Dockerfiles for the backend, worker and frontend images |
| **to-tickets** | [mattpocock/skills](https://github.com/mattpocock/skills/tree/main/skills/engineering/to-tickets) | MIT | `/to-tickets` (user-invoked only): in the one-time up-front planning pass, drafts every sprint's checklist as vertical-slice Jira Tasks with blocking links, then creates them under each sprint's Epic after approval. Its Jira configuration is in [`JIRA_PLANNING.md`](JIRA_PLANNING.md#using-to-tickets) |

| **system-design** | [anthropics/knowledge-work-plugins](https://github.com/anthropics/knowledge-work-plugins/tree/main/engineering/skills/system-design) | Apache-2.0 | Framework for designing components, APIs, data models and service boundaries: requirements, high-level design, deep dive, trade-offs. Complements `DEVELOPMENT_LIFECYCLE.md`; it never overrides it |
| **architecture** | [anthropics/knowledge-work-plugins](https://github.com/anthropics/knowledge-work-plugins/tree/main/engineering/skills/architecture) | Apache-2.0 | `/architecture`: weighs options and trade-offs for a technical decision. Record the outcome with `/new-adr` (project template), not with this skill's own ADR format |
| **project-progress** | First-party (this repo; not in `skills-lock.json`, which tracks third-party sources only) | Project's own | `/project-progress [short \| page]`: whole-project report as a project manager would give it. Covers RAG status, progress by Tasks and size, each sprint's real start and close dates (the project has no deadline, so no planned value or forecast), features vs the MVP checklist, tech stack, folder and codebase state, environments, quality gates, ADRs, risks and next steps. `scripts/collect.py` (stdlib, read-only, reads tracked files only and `.env.example` names only) gathers the facts as JSON; `page` also publishes the report as a private artifact. Chosen over the skills.sh status-report skills (under 100 installs each, and none can read this plan or `jira.py`). Tests: `uv run --no-project --with pytest pytest .claude/skills/project-progress/scripts` |
| **graphify** | [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify) `graphifyy` 0.9.122, installed with its own CLI (`graphify install --project`), so it isn't in `skills-lock.json` | Apache-2.0 | **Deferred tool: only from Sprint 4; in use since SCRUM-112, 11 Dec 2026** ([rules below](#graphify-rules)). A code knowledge graph (tree-sitter AST, local, no LLM): `graphify update .` builds `graphify-out/` (git-ignored); `graphify path A B`, `graphify explain X` and `graphify query "…"` answer cross-module questions (API ↔ worker ↔ GitHub ↔ frontend) and check the "only X does Y" invariants. **Not** for questions inside one module (grep and read stay the default), **not** the semantic pass over docs/PDFs/images, and **never** its hooks or `CLAUDE.md` wiring. Chosen after review on 27 Nov 2026: too little code to pay off before Sprint 4 |

Built-in skills the rules also reference (shipped with Claude Code, nothing to install): **`claude-api`** for AI provider code (`ai.md`).

> **Local changes to third-party skills** (reapply after `npx skills update`, which overwrites them):
> - `ui-ux-pro-max/SKILL.md`: script paths changed from `${CLAUDE_PLUGIN_ROOT}/.claude/skills/...` to `.claude/skills/...` so it works as a project skill.
> - `to-tickets/SKILL.md`: the "run `/setup-matt-pocock-skills`" line now points to `docs/JIRA_PLANNING.md` § Using `/to-tickets` (Jira `SCRUM` configuration). `LICENSE` was added from upstream, because the installer copies only the skill folder.
>
> - `architecture/SKILL.md`: the `CONNECTORS.md` link (a file that doesn't exist in this repo) now points to `/new-adr` and the `jira` MCP server. `LICENSE` (Apache-2.0) was added to both `architecture` and `system-design` from upstream, because the installer copies only the skill folder.
>
> - `graphify` (installed by `graphify install --project`, not `npx skills`): the `description` is narrowed to the Sprint 4+ uses in the [graphify rules](#graphify-rules) (upstream says "use for any question about a codebase", which would trigger it in every session), and a "ReleaseGuard local rules" note sits above the title (code pass only, no Gemini key, no hooks or `CLAUDE.md` wiring, no Step 1 auto-install, no URL clones). The installer's other writes are **reverted**: on Windows it also adds `PreToolUse` (`graphify hook-guard search\|read`) and `SessionStart` hooks to `.claude/settings.json` (plus a `.graphify-bak` copy), a "query the graph first" section to the root `CLAUDE.md` and a `.claude/CLAUDE.md` registration. `LICENSE` (Apache-2.0) was added from upstream. **To update:** `uv tool upgrade graphifyy`, run `graphify install --project`, then `git checkout -- .claude/settings.json CLAUDE.md`, delete `.claude/CLAUDE.md` and `.claude/settings.json.graphify-bak`, and reapply the two `SKILL.md` changes.
>
> **Known issue, not patched:** `webapp-testing/scripts/with_server.py` leaves `node` running on Windows and can hang on full output pipes. Start the app yourself as a background task and run Playwright directly (see `frontend.md`).

### graphify rules
Some tools only pay off once the code is big enough. They're installed and documented up front but **not used before their sprint** unless the user asks for them by name; each one has an activation Task in that sprint of `PROJECT_PLAN.md`. `maintenance.md` §4 keeps the always-on part.

| Tool | From | Use it only for |
|---|---|---|
| `graphify` (skill + `graphifyy` CLI) | **Sprint 4** (SCRUM-112), when the worker, GitHub dispatch, health checks and rollback all meet | A question that crosses 3 or more modules or processes (API ↔ worker ↔ GitHub ↔ frontend); checking the "only X does Y" invariants (only `deployment_service` sets `status`; the API process never calls GitHub, the LLM or health URLs); the impact of a change to a shared module (`graphify path`, `graphify explain`, `graphify query`) |

- **Code pass only:** `graphify update .` (tree-sitter AST: local, no LLM, no tokens). Never run the semantic pass over docs, PDFs or images, and never with `GEMINI_API_KEY` or `GOOGLE_API_KEY` set, because it would send project text to an outside provider.
- **No always-on wiring.** Never run `graphify install`, `graphify claude install` or `graphify hook install`. On Windows, `graphify install --project` also adds `PreToolUse` and `SessionStart` hooks to `.claude/settings.json` and a "query the graph first" section to the root `CLAUDE.md`; revert both if they appear. To update the skill, follow the local-changes note above.
- **Rebuild before you trust it** (`graphify update .`). `graphify-out/` is git-ignored and never committed. A graph answer marked `INFERRED` is a lead, not a fact: confirm it in the code before acting on it.
- Grep and Read stay the default for anything inside one module.

## Hooks, agents and commands

| Item | Type | What it does |
|---|---|---|
| `.claude/hooks/session_start.py` | SessionStart hook (startup, resume, clear, compact) | When the current branch has a plan saved by `task.py start --plan`, prints `task.py status` (plan path, done / next / remaining) so a new, resumed, cleared or compacted session picks up a half-done `/bulk` run. Silent on other branches; fails open. Tests: `test_session_start.py` |
| `.claude/hooks/pre_bash.py` | PreToolUse hook (Bash, PowerShell) | Blocks commands that read `.env`, `*.pem` or `*.key` (`.env.example` is allowed). `settings.json` allows `git add`/`git commit` without a prompt, so it blocks any commit that would skip or redirect the pre-commit hooks (`--no-verify`, `-n`, `SKIP=` or `GIT_*` settings, `git -c`, `--config-env`, writing `core.hooksPath`, a commit inside text a shell runs, an expansion in flag position) or commit a secret path, plus `git add -f` and staging `.env`/`*.pem`/`*.key`. It reads arguments the way the shell does and fails closed. Anything that isn't the plain shape (`cd`, `git add <paths>`, `git commit` with known flags, joined by `&&` or `;`; the `-m "$(cat <<'EOF' … EOF)"` form counts) gets a permission prompt instead of the allow rule, so a gap in the block list can't run unseen. Run a `GIT_*=… git rebase` in its own command, not next to a commit. On `git commit` it also runs `gitleaks` on staged changes **if a `gitleaks` binary is on `PATH`** and blocks on findings. The main secret gate is the pre-commit gitleaks hook, which needs no separate install. On `git push` and `gh pr create`, blocks a branch that already has a merged PR (stale branches re-pushed after a rebase-merge make duplicate PRs with conflicts); fails open without `gh`. Blocks merging a PR from the shell (`gh pr merge`, or REST/GraphQL merges through `gh api`), because the user merges by hand. Tests: `test_pre_bash.py` |
| `.claude/hooks/builder_guard.py` | PreToolUse hook (Read, Bash), **`task-builder` agents only** (by the hook input's `agent_type`) | The builder token budget: a builder pays for every byte it reads on every later turn, and reading was 50–60% of builder cost in Sprint 2. Blocks a whole Read of a file over 300 lines or a Read `limit` over 250 (grep -n, then a ranged Read); `cat`/`head`/`tail`/`less`/`nl` dumps over 120 lines, globs, and any read of a `.claude/rules/*.md` file (rules auto-load); `sed -n` ranges over 250 lines; and shell writes (`cat >`, `tee`, a `>` redirect onto a source file, python writing files), so edits go through Edit/Write and `post_edit.py`. Fails open on anything it can't parse. Tests: `test_builder_guard.py` |
| `.claude/hooks/post_edit.py` | PostToolUse hook (Edit, Write, MultiEdit) | Backend `*.py`: `uv run ruff format` + `ruff check --fix`. Frontend TS/JS: `eslint --fix` (eslint's JS entry run with `node`, so route-group paths like `app/(app)/…` work on Windows). Silent until `backend/pyproject.toml` or `frontend/node_modules` exists. Regression tests: `uv run --no-project --with pytest pytest .claude/hooks` |
| `task-builder` | Subagent | Builds exactly one Task of a `/bulk` run in a fresh context (`model: sonnet`, `effort: medium`; `/bulk` passes `high` for tier-3 Tasks; `maxTurns: 70`, `autoCompactWindow: 120000`): reads the saved read-only plan and the Task's acceptance criteria, starts from its row's `Reuse:` ranges under `builder_guard.py`'s read budget, stops and reports after 45 tool calls without reaching the gate, implements it, runs the tests it touches, then `check.py gate` for its areas once, stops after three identical failures, ticks the plan and makes one commit with a `Bulk-Task: <key>` trailer. Its reply carries a one-line DoD for `/dod-check` and a **Try it** note (page or endpoint, role, steps, expected result, one failure check). Never pushes, branches or spawns agents |
| `release-safety-reviewer` | Subagent | Read-only review of a diff against the state-machine, approval, concurrency, tenancy, webhook, dispatch and secrets invariants. `model: opus` (stays on Opus when a run uses Sonnet) and `omitClaudeMd: true` (it reads `security.md` and the guide sections itself, so CLAUDE.md and the other always-on rules aren't loaded on each of its turns) |
| `/sprint-status` | Command | Current sprint summary from the plan and Jira |
| `/sprint-plan` | Command | Rest of the sprint as tracks, run one after another: each track is one `/bulk` command with its Tasks listed, plus a model per track (by review tier) |
| `/new-adr <title>` | Command | Creates the next `docs/adr/NNNN-*.md` from the template |
| `/lesson <bug>` | Command | Records a lesson in the matching rules file (only when `maintenance.md` §3 says so) |
| `/dod-check` | Command | Walks the Definition of Done: `check.py dod` decides the mechanical items; the judgment items use the builders' DoD lines and the review verdicts, reading a diff hunk only for what they don't cover |
| `/bulk last N \| rest \| <keys> \| done` | Command | How every run goes, one Task or several: one plan (each row with a `Reuse:` line and at most 8 code files, which `task.py start --plan` checks; approved with "clear context", ending with its own `task.py start` command; the build runs only in a fresh `/bulk` session), one branch, a commit per Task built by its own fresh `task-builder` agent, then once for the set: `check.py tier`, the gate and the tier's reviews started in parallel, `/dod-check`, one push and one PR whose "How to test", like the final message, gives per-Task "Try it yourself" steps for checking it by hand. No arguments resumes a saved run; `done` marks the Tasks Done after the user merges |
| `.claude/scripts/jira.py` | Script (stdlib Python) | Primary Jira path: `brief`, `start`, `done`, `today` and `sprint-close` across many tickets per call, in compact output, with `--dry-run` on writes. Reads `JIRA_URL`, `JIRA_EMAIL` and `JIRA_API_TOKEN`; never prints them. `tick` (local, no credentials) ticks plan checkboxes and fills "Done today" without Claude reading the plan. Tests: `.claude/scripts/test_jira.py` |
| `.claude/scripts/task.py` | Script (stdlib Python) | One call each to start and finish a Task or bulk set. `start` pulls `main`, creates the branch, commits the Today edit and runs `jira start`; with `--plan` it also saves the approved plan read-only in the git dir (`rg-bulk/`, never committed, sha256-checked, never overwritten). `start` refuses while a blocker outside the key set isn't Done (`--ignore-blockers`; Jira down only warns). `status` shows that plan's done / next / remaining from the `Bulk-Task` commit trailers. `finish` refuses unless the PR is merged, then runs `jira done` for every key, pulls `main`, removes a clean linked worktree holding the branch, deletes the branch and runs `sprint-close`, and deletes the saved plan. It ends with `release` (also its own subcommand): a GitHub release, which creates the tag, for every sprint plan §3 shows as closed and that has none, on the merge commit of its `docs/sprint-<N>-close` PR. Tests: `.claude/scripts/test_task.py` |
| `.claude/scripts/check.py` | Script (stdlib Python) | One call each, short output. `gate` runs the CLAUDE.md checks for the changed areas (backend, migrations round trip, api-types drift, frontend, tooling) side by side, one line per check and the tail of a failing one. `tier` applies the review tier table (a test keeps it in sync with `git-workflow.md`) and says whether `/security-review` is needed and why. `dod` prints the mechanical Definition of Done as the PR checklist. Tests: `.claude/scripts/test_check.py`; the tooling gate also runs `infra/tests` (the infra script and monitoring overlay tests) |
| `/project-progress [short \| page]` | Skill | Full project report for stakeholders (RAG, progress, real sprint dates, features, stack, environments, risks) from `skills/project-progress/scripts/collect.py` (tests: `test_collect.py`) and `jira.py`; `page` publishes it as an artifact |

Hooks run with `python`. On Windows, if `python` opens the Microsoft Store stub, install Python from python.org or change the hook command to `py -3` in your `.claude/settings.local.json`.

**Settings that keep runs fast and lean.**
- `settings.json` sets `showClearContextOnPlanAccept`, so the plan dialog can approve and clear the planning context.
- It allows the read-only scripts (`task.py status`, `check.py`), `pnpm test`, and `git add`/`git commit` (guarded by `pre_bash.py`) without a prompt. Push still asks.
- Your own `.claude/settings.local.json` is git-ignored, so other projects are unaffected. It can:
  - apply edits without asking: `"permissions": {"defaultMode": "acceptEdits"}`
  - hide the personal skills, plugins and claude.ai connectors this project doesn't use, whose descriptions every session otherwise loads: `"skillOverrides": {"<skill>": "off"}`, `"enabledPlugins": {"<plugin>@<marketplace>": false}`, `"disableClaudeAiConnectors": true`

  Check the effect with `/context`.

---

## Setup after cloning

### 1. Prerequisites
- [Claude Code](https://claude.com/claude-code)
- Python 3.12+ on `PATH` as `python` (hooks) and [uv](https://docs.astral.sh/uv/)
- [GitHub CLI](https://cli.github.com/): `winget install GitHub.cli` (Windows) or `brew install gh` (macOS)
- [pre-commit](https://pre-commit.com/): `uv tool install pre-commit`, then `pre-commit install` in the clone. It runs gitleaks, Ruff, ESLint and Prettier on every commit and downloads gitleaks itself
- Optional: a [gitleaks](https://github.com/gitleaks/gitleaks) binary on `PATH` (`winget install gitleaks` or `brew install gitleaks`) so the Claude commit hook also scans, and for ad hoc scans (`gitleaks git --redact .`)
- Playwright for `webapp-testing`, isolated from your global Python: `uv tool install playwright && playwright install chromium`
- From Sprint 4, the graphify CLI for the `graphify` skill: `uv tool install graphifyy==0.9.122` (note the double y; other `graphify*` packages on PyPI aren't the official one)

### 2. Plugins
Open the repository in Claude Code and accept the prompt to install the project's plugins. If no prompt appears, install them yourself:

```bash
claude plugin install github@claude-plugins-official --scope project
claude plugin install context7@claude-plugins-official --scope project
claude plugin install security-guidance@claude-plugins-official --scope project
claude plugin install commit-commands@claude-plugins-official --scope project
claude plugin install claude-md-management@claude-plugins-official --scope project
```

### 3. Skills
The skills are committed in `.claude/skills/`, so they load automatically. To reinstall them from source:

```bash
npx skills experimental_install
```

### 4. GitHub authentication
The `github` plugin reads a token from the `GITHUB_PERSONAL_ACCESS_TOKEN` environment variable. Use a **fine-grained personal access token**, not the `gh` CLI's broad OAuth token:

1. GitHub → Settings → Developer settings → Fine-grained tokens → **Generate new token**.
2. **Expiration:** 90 days or less. **Repository access:** only `releaseguard` and `taskflow`.
3. **Permissions:** Contents (read/write), Pull requests (read/write), Issues (read/write), Actions (read/write), Metadata (read). Nothing else.
4. Store it as a user environment variable (it is never printed or committed):

**Windows (PowerShell):**
```powershell
[Environment]::SetEnvironmentVariable("GITHUB_PERSONAL_ACCESS_TOKEN", (Read-Host -AsSecureString "Token" | ConvertFrom-SecureString -AsPlainText), "User")
```

**macOS / Linux:** add `export GITHUB_PERSONAL_ACCESS_TOKEN="…"` to a file only you can read (e.g. `~/.config/secrets.sh`, `chmod 600`) and source it from `~/.zshrc` or `~/.bashrc`.

Fully restart your editor or terminal afterwards. Set a reminder to rotate the token before it expires.

> **Never** put the token in `.env`, in a committed file, or in a chat message. If it leaks, delete it on GitHub immediately and create a new one.

### 5. Context7 and Jira authentication
In Claude Code run `/mcp` → choose **context7** → **Authenticate**, finish in the browser.

For Jira, create an API token at <https://id.atlassian.com/manage-profile/security/api-tokens> and store three **user environment variables** the same way as the GitHub token above: `JIRA_URL` (e.g. `https://yourorg.atlassian.net`), `JIRA_EMAIL` and `JIRA_API_TOKEN`. Restart your editor, open the repo and approve the project's **jira** server when prompted. `.mcp.json` passes them to `mcp-atlassian` (mapping `JIRA_EMAIL` to its `JIRA_USERNAME`); the REST fallback in `jira-workflow.md` uses the same variables.

> If `/mcp` shows **jira** connected but no `jira_*` tools appear, a variable is missing: `mcp-atlassian` starts without Jira credentials but exposes zero tools. Also remove any older user-level copy (`claude mcp remove jira -s user`) so only the project one runs.

### 6. Check everything
```bash
claude plugin list   # all five plugins: enabled
claude mcp list      # github, context7 and jira: Connected
```
In a session, `/memory` lists the loaded `CLAUDE.md` and rules, and `/hooks` lists the three hooks.

---

## Adding a new tool

Do all of this **in the same change** (`maintenance.md` §1 points here):

1. Install it with **project scope**:
   - Skills: `npx skills add <repo> --skill <name> -a claude-code --copy -y`. Use `--copy`, because symlinks point outside the repo and wouldn't be pushed. Never use `-g`.
   - Plugins: `claude plugin install <name>@<marketplace> --scope project`.
   - MCP servers: add them to `.mcp.json` and to `enabledMcpjsonServers` in `.claude/settings.json`. Prefer OAuth over tokens; never put a secret in `.mcp.json`.
2. **Review** a third-party skill's files before committing them (scripts, network calls, shell execution). Skills run with full agent permissions.
3. Keep the upstream **license file** inside the skill folder.
4. Check git tracks it: `git check-ignore -v .claude/skills/<name>/SKILL.md` must print nothing. The skill folder, `skills-lock.json`, `.claude/settings.json` and `.mcp.json` go in the same commit.
5. Add a row to the matching table above, to the tooling table in [`CLAUDE.md`](../CLAUDE.md), and to the README "Built with Claude Code" list.
6. Removing a tool means removing it from all of the above too.

## Adding a new rule

Put it in the matching file in [`.claude/rules/`](../.claude/rules/). If none fits, create a new file with a `paths:` frontmatter (so it loads only where it's relevant) and add it to the rules table in [`CLAUDE.md`](../CLAUDE.md). Keep `CLAUDE.md` itself short.
