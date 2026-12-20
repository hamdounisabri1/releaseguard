# Git and workflow rules

## Branches and commits
- Trunk-based. `main` is protected on both repos (ruleset `protect-main`: PR required, rebase-merge only, no bypass; see `infra/README.md`), so a direct push fails with GH013. Never commit to `main`.
- One Task = one branch = one PR, from an up-to-date `main`, short-lived (merged before the next Task starts): `feat/SCRUM-12-approval-gate` (also `fix/`, `chore/`, `docs/`, `test/`). **Bulk** (the user names several Tasks to finish together): one branch `<type>/SCRUM-<first>-<last>-<desc>`, one PR whose title lists every key, one commit per Task, no push until the whole set is done. Run it with `/bulk`: `task.py start --plan` saves the approved plan read-only (never edit it), and each Task is built by its own fresh `task-builder` agent, whose commit carries a `Bulk-Task: <key>` trailer that `task.py status` counts.
- **Never stack Task PRs.** Rebase-merge re-creates the lower PR's commits with new SHAs, so a stacked branch conflicts. If a stack exists: `git rebase --onto origin/main <old-tip> <next-branch>`, then `git push --force-with-lease`.
- **Rebase-merge keeps every commit on `main`**, so each one is a real step that builds and passes on its own: a Conventional Commit with a scope (`api`, `web`, `worker`, `db`, `github`, `ai`, `infra`, `docs`) and the Jira key, for example `feat(api): SCRUM-12 block self-approval when policy enabled`. No `wip` or `fix typo` commits: fold follow-ups in with `git commit --fixup <sha>` and `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash origin/main`. Rebase onto `origin/main` when the branch falls behind.
- **Commit on demand:** when the user asks for a commit or push, do it right away (check `git diff --staged` for secrets first; if on `main`, create the Task branch first).
- SemVer release `v0.N.0` on `main` at each sprint close, `v1.0.0` for the MVP. `task.py finish` publishes it (and so the tag) without asking (`jira-workflow.md` §4); any other tag is pushed only when the user asks.

## Task lifecycle
The user starts each run in plan mode, through `/bulk` (one or more Tasks; its file has the details). Jira steps are in `jira-workflow.md`. **One session per run**, and plans are approved with "clear context", so building and shipping never carry the planning reads: the message before ExitPlanMode always ends with "Approve with **clear context**", and a session that still holds the planning reads after approval runs `task.py start`, then stops and tells the user to run `/clear`, then `/bulk` (`/bulk` § Build loop step 1).

1. **Plan:** `py -3 .claude/scripts/jira.py brief <key>` (status, estimate, blockers, acceptance criteria in one call). Read only the files you will change and the rules for their area; `grep -n` a heading, then do a ranged Read of the big docs (`PROJECT_PLAN.md`, `DEVELOPMENT_LIFECYCLE.md`), never the whole file. Keep the plan short (files, tests including failure paths, docs, review tier, model and effort), end it with its start command, then ExitPlanMode.
2. **Start:** `py -3 .claude/scripts/task.py start <keys> --branch <branch> --comment "<≤5-line plan>" --plan <plan file>`. It refuses while a blocker isn't Done or when the plan is over the builder budget (a row without `Reuse:`, over 8 code files or with an opus builder; `--allow-large`/`--allow-opus` override), pulls `main`, creates the branch, commits the uncommitted "Today" edit as its first commit, and moves the Tasks to In Progress.
3. **Build:** in a fresh session (`/clear`, then `/bulk`; never the session that holds the planning reads), one `task-builder` agent per Task; commit after each green step, running only the tests you touched (the post-edit hook lints each edited file). A commit never skips the hooks (`pre_bash.py` blocks `--no-verify`).
4. **Gate, once:** `py -3 .claude/scripts/check.py gate` runs the full local checks for the changed areas in one call.
5. **Review before the first push**, by the tier table below (`check.py tier` applies it): start the gate, the safety reviewer and `/code-review` in one message, in parallel. Fold fixes in with `--fixup` and autosquash, so no "address review findings" commits reach the PR; after fixes, re-run the gate, not the full review.
6. **Tick:** `py -3 .claude/scripts/jira.py tick <keys>`, then commit it (`docs(docs): SCRUM-n tick plan`) or fold it into the last commit. **Leave no edit behind on `main`:** every file change, including the plan tick, the Today block and sprint-close edits, goes in through a PR, before the merge.
7. **Ship without asking** (user preference): `/dod-check` (from `check.py dod`), then one push and a ready-for-review PR from `.github/pull_request_template.md`. Watch CI with `gh pr checks <n> --watch` in the background (don't poll it), then tell the user the PR is ready to merge, ending with the **Try it yourself** steps for each Task (page or endpoint, role, steps, expected result, one failure check; shared setup in `/bulk` § Try it yourself).
8. **The user merges every PR by hand. Claude never merges.** `settings.json` denies `gh pr merge` and the MCP merge tool, and `pre_bash.py` blocks merges through `gh api`.
9. **Finish:** once the user has merged, run `py -3 .claude/scripts/task.py finish`. It checks the PR is `MERGED`, marks every key Done, pulls `main`, removes a linked worktree holding the branch, deletes the local branch with `-D` and checks whether the sprint can close.

**A bulk run is uninterrupted** from the first builder to the open PR: no pauses or check-ins between Tasks, and review fixes are made without asking. It stops only when finished or for a very important question or decision that is the user's (`/bulk` § Build loop).

**Unfinished at session end** (non-bulk work, or a bulk run stopped by a real blocker): remind the user and push only once they say so; the first push opens a **draft** PR.

**A merged branch is finished:** delete it as soon as its PR shows `MERGED` (`task.py finish` does this), and never push it or open a PR from it again. Its old SHAs would restore the branch and show merged work as new, with conflicts. Follow-up work goes on a new branch from `main`. `pre_bash.py` blocks `git push` and `gh pr create` for a branch that has a merged PR.

## Pull requests and review tiers
Pick the reviews from the changed paths (`git diff --name-only main...HEAD`). The highest tier any file reaches wins. `py -3 .claude/scripts/check.py tier` applies this table (a test keeps the two in sync); paths it doesn't know count as tier 1.

| Tier | Changed paths | Reviews |
|---|---|---|
| 0 | Only `docs/**`, `*.md` or `.claude/**` process files | none, and a short `/dod-check` |
| 1 | `frontend/**`, `infra/**`, tests only | `/code-review low` + `/dod-check` |
| 2 | Any other backend or worker code | `/code-review medium` + `/dod-check` |
| 3 | `services/{deployment,approval,auth,github,release}*`, `core/{webhooks,oidc,permissions,security}*`, `api/deps.py`, `api/v1/github*`, `repositories/**`, `backend/migrations/versions/**`, `worker/handlers/**`, `.github/workflows/**`, the health-check SSRF guard, AI sanitizer | tier 2 + the `release-safety-reviewer` agent, plus `/security-review` when a security primitive changed (below) |

**`/security-review` triggers** (`check.py tier` names the file):
- any change to `services/auth_service.py`, `core/{security,passwords,oidc,webhooks}.py`, `api/deps.py`, `repositories/identity.py`, the SSRF guard or the AI sanitizer
- a changed line that touches token, JWT, secret, OAuth or signature code in `services/github_client.py` or `worker/handlers/github_installation.py`, or middleware, Origin, proxy or CORS code in `main.py`

A feature that only calls these doesn't trigger it; the safety reviewer still checks the token and secret invariants on every tier-3 diff.

Always pass `/code-review` its level: with no level it reuses the last one typed. Review the combined diff once per PR (bulk included), not once per commit.

## Definition of Done
- [ ] Acceptance criteria met, including permission-denied and failure paths
- [ ] Backend permission check plus workspace scoping verified
- [ ] Tests added or updated, CI green (lint, types, tests, Trivy)
- [ ] Alembic migration included, reversible, tested on a fresh database
- [ ] UI has empty, loading, error and permission-denied states (where relevant)
- [ ] State-changing actions write audit entries
- [ ] Docs, OpenAPI descriptions, `.env.example`, `CLAUDE.md` and `.claude/rules/` updated (see "Keep the docs in sync" in CLAUDE.md)
- [ ] Bug fixes: a regression test, plus a lesson under `## Lessons learned` in the matching rules file (see `maintenance.md`)
- [ ] New skills or plugins: committed and documented (see `maintenance.md`)
- [ ] Plan checkbox ticked on the branch (`jira.py tick`)
- [ ] From Sprint 6 onward: deployed and checked on the VPS

## Decisions and scope
- Record significant technical decisions as ADRs (`/new-adr` → `docs/adr/NNNN-title.md`).
- Don't add out-of-scope v1 features (Kubernetes, other CI providers, canary or blue-green, automatic rollback, a policy language). There is no deadline and no cut list: never weaken the **non-negotiables** in `docs/PROJECT_PLAN.md` §6 to make a Task smaller.

## Lessons learned
- **Delete a Task's local branch the moment its PR shows `MERGED`.** Why: a stale `feat/SCRUM-28-login-page` was pushed after its rebase-merge, which restored it on GitHub and opened duplicate PR #21 with conflicts. (2026-11-27, PR #21) Enforced by `task.py finish` and the `pre_bash.py` push block.
