---
description: Bulk mode - plan, build and ship one or more Tasks on one branch and one PR, each Task in a fresh context
argument-hint: last N | rest | SCRUM-27 SCRUM-28 … | (none: resume) | done
---

Bulk mode for ReleaseGuard: the Task lifecycle in `git-workflow.md`, for one or more Tasks on one branch and one PR (a single Task is a run of one). Arguments: `$ARGUMENTS`.

**Each Task is built by its own `task-builder` agent** (`.claude/agents/task-builder.md`), which starts with an empty context. The main session only orchestrates and ships, so its context stays small. The approved plan is saved read-only and is what the agents share. **One session per run:** the next run starts in a new session.

**No Explore or Plan subagents; one `task-builder` per Task. Never read `docs/PROJECT_PLAN.md` or `docs/DEVELOPMENT_LIFECYCLE.md` whole:** `grep -n` the heading first, then do a ranged Read.

## `done`: after the user has merged the PR
`py -3 .claude/scripts/task.py finish [--comment "<what changed, how tested>"]`. It refuses unless the PR is `MERGED`, then:
- marks every key in the PR title Done
- pulls `main`, removes a linked worktree holding the branch, deletes the branch and the saved plan
- runs `sprint-close`; if that closes the sprint, do the sprint-close PR (`jira-workflow.md` §4)

Report in 3 lines or fewer.

## No arguments: resume
If `py -3 .claude/scripts/task.py status` finds a saved plan for the current branch, continue the Build loop at `next` (or the Finish phase if `next: none`). The SessionStart hook prints the same status when a session starts, resumes, clears or compacts. Otherwise, ask which Tasks to run.

## Plan phase (the user is in plan mode)
1. `py -3 .claude/scripts/jira.py brief --last N` (`--open` for `rest`, or the listed keys). Drop Tasks that are already Done. If a blocker is outside the set and not Done, say so and propose an order or a smaller set (`task.py start` refuses it anyway).
2. Ranged reads only:
   - the rules files for the Tasks' `area:*` labels
   - the guide sections their acceptance criteria cite
   - the files you'll change
3. One compact plan of about 40 lines. Each builder agent reads it cold, so every row must stand on its own:
   - a table `Task | files | tests (incl. failure paths) | docs | model · effort`. **Effort by tier:** `high` for a tier-3 Task, `medium` otherwise; raise one to `high` for tricky logic. Model: `sonnet` unless the Task needs `opus`.
   - the commit order (the keys in build order)
   - the branch `<type>/SCRUM-<first>[-<last>]-<desc>`
   - the expected review tier (`git-workflow.md`)
   - **last line, the literal start command** with this plan file's own path: `py -3 .claude/scripts/task.py start <keys> --branch <branch> --comment "<≤5-line plan>" --plan <path of this plan file>`

   Then ExitPlanMode. The user approves with **"clear context"** (`showClearContextOnPlanAccept`), so the build runs without the planning reads.

## Build loop (after approval, fully automatic)
1. Run the start command from the plan's last line. It refuses when a blocker isn't Done: report that and stop. It saves the plan read-only in the git dir (never committed), with the key order and a sha256. **Never edit the saved plan.** A scope change needs the user's OK and goes in the PR body. If the context was not cleared on approval, say in one line that `/clear` then `/bulk` continues in a fresh context (optional).
2. For each key, in order, **one at a time** (they share one branch):
   1. Spawn `Agent(subagent_type="task-builder", description="Build <key>", prompt="Build <key> of the bulk run on <branch>. Run every command in the foreground with a time limit; no background commands.", effort=<the row's effort>)`, adding `model` only when the row names one other than `sonnet`.
   2. Wait for its completion notification. Don't poll it, and don't read its files or the diff. Keep its reply: its DoD line is evidence for `/dod-check`.
   3. Check: `task.py status` shows the key as done **and** `git status --porcelain` is empty. If the reply says the agent is still "waiting on" background work, or the check fails because of it, don't go on: wait for it or stop it first (`TaskStop`). **Never run two test runs at once** (builders, the gate and reviewers share one test database), and start no gate while a builder's run is open.
   4. If the check fails: send **one** `SendMessage` to the same agent with the failure. If it still fails, stop and report to the user (what's done, what failed, the agent's reply).

   **No push between Tasks.** If the session must end mid-set, ask before pushing a backup.

## Finish phase (main session, once for the whole set)
1. `py -3 .claude/scripts/check.py tier`: the tier, the reviews, and whether `/security-review` is needed.
2. **In one message, in parallel:** `py -3 .claude/scripts/check.py gate` (Bash, `run_in_background`), the `release-safety-reviewer` agent (tier 3 only; it runs in the background) and `/code-review <the tier's level>`. Then `/security-review` if `tier` said yes. Review the combined diff, once.
3. Fix findings as `--fixup` commits on their Task's commit, then autosquash (it keeps the `Bulk-Task` trailers). Re-run `check.py gate`; don't run a second full review. When a tier-3 finding was fixed, `SendMessage` the fix-up diff to the same safety reviewer.
4. `/dod-check` (it starts from `check.py dod`), then **one push** and **one PR** from `.github/pull_request_template.md`, titled with every key. Run `gh pr checks <n> --watch` in the background, then say the PR is ready to merge (Claude never merges). The Tasks stay In Progress until `/bulk done`.
5. While CI runs and the user reviews, the next run can be planned in a new session (plan mode is read-only); its start waits until this PR is merged and finished.
