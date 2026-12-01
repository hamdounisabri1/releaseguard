---
description: Bulk mode - plan, build and ship several Tasks on one branch and one PR, each Task in a fresh context
argument-hint: last N | rest | SCRUM-27 SCRUM-28 … | (none: resume) | done
---

Bulk mode for ReleaseGuard: the Task lifecycle in `git-workflow.md`, for several Tasks on one branch and one PR. Arguments: `$ARGUMENTS`.

**Each Task is built by its own `task-builder` agent** (`.claude/agents/task-builder.md`), which starts with an empty context. The main session only orchestrates, so its context doesn't grow from Task to Task, and nobody has to type `/clear`. The approved plan is saved read-only and is what the agents share.

**No Explore or Plan subagents; one `task-builder` per Task. Never read `docs/PROJECT_PLAN.md` or `docs/DEVELOPMENT_LIFECYCLE.md` whole:** `grep -n` the heading first, then do a ranged Read.

## `done`: after the user has merged the PR
`py -3 .claude/scripts/task.py finish [--comment "<what changed, how tested>"]`. It refuses unless the PR is `MERGED`, then:
- marks every key in the PR title Done
- pulls `main`, deletes the branch and the saved plan
- runs `sprint-close`; if that closes the sprint, do the sprint-close PR (`jira-workflow.md` §4)

Report in 3 lines or fewer.

## No arguments: resume
If `py -3 .claude/scripts/task.py status` finds a saved plan for the current branch, continue the Build loop at `next` (or the Finish phase if `next: none`). The SessionStart hook prints the same status when a session starts, resumes or compacts. Otherwise, ask which Tasks to run.

## Plan phase (the user is in plan mode)
1. `py -3 .claude/scripts/jira.py brief --last N` (`--open` for `rest`, or the listed keys). Drop Tasks that are already Done. If a blocker is outside the set and not Done, say so and propose an order or a smaller set.
2. Ranged reads only:
   - the rules files for the Tasks' `area:*` labels
   - the guide sections their acceptance criteria cite
   - the files you'll change
3. One compact plan of about 40 lines. Each builder agent reads it cold, so every row must stand on its own:
   - a table `Task | files | tests (incl. failure paths) | docs`
   - the commit order (the keys in build order)
   - the branch `<type>/SCRUM-<first>-<last>-<desc>`
   - the review tier (`git-workflow.md`)
   - optionally a model per Task (`/sprint-plan` suggests one; `sonnet` is the default)

   Then ExitPlanMode.

## Build loop (after approval, fully automatic)
1. `py -3 .claude/scripts/task.py start <keys in build order> --branch <branch> --comment "<≤5-line plan>" --plan <the approved plan file>`. This saves the plan read-only in the git dir (never committed), with the key order and a sha256. **Never edit the saved plan.** A scope change needs the user's OK and goes in the PR body.
2. For each key, in order, **one at a time** (they share one branch):
   1. Spawn `Agent(subagent_type="task-builder", description="Build <key>", prompt="Build <key> of the bulk run on <branch>.")`, adding `model` only when the plan names one for that Task.
   2. Wait for its completion notification. Don't poll it, and don't read its files or the diff.
   3. Check: `task.py status` shows the key as done **and** `git status --porcelain` is empty.
   4. If the check fails: send **one** `SendMessage` to the same agent with the failure. If it still fails, stop and report to the user (what's done, what failed, the agent's reply).

   **No push between Tasks.** If the session must end mid-set, ask before pushing a backup.

## Finish phase (main session, once for the whole set)
1. **Full local gate, once**, for the changed areas.
2. **Reviews by tier, on the combined diff, before pushing.** Fold fixes into their Task's commit with `--fixup` and autosquash (autosquash keeps the `Bulk-Task` trailers).
3. `/dod-check`, then **one push** and **one PR** from `.github/pull_request_template.md`, titled with every key. Run `gh pr checks <n> --watch` in the background, then say the PR is ready to merge (Claude never merges). The Tasks stay In Progress until `/bulk done`.
