---
description: Bulk mode - plan, build and ship several Tasks on one branch and one PR, with few calls
argument-hint: last N | rest | SCRUM-27 SCRUM-28 … | done
---

Bulk mode for ReleaseGuard: the Task lifecycle in `git-workflow.md`, for several Tasks on one branch and one PR, with as few tool calls and as little context as possible. Arguments: `$ARGUMENTS`.

**No Explore or Plan subagents. Never read `docs/PROJECT_PLAN.md` or `docs/DEVELOPMENT_LIFECYCLE.md` whole:** `grep -n` the heading first, then do a ranged Read.

## `done`: after the user has merged the PR
`py -3 .claude/scripts/task.py finish [--comment "<what changed, how tested>"]`. It refuses unless the PR is `MERGED`, then:
- marks every key in the PR title Done
- pulls `main` and deletes the branch
- runs `sprint-close`; if that closes the sprint, do the sprint-close PR (`jira-workflow.md` §4)

Report in 3 lines or fewer.

## Plan phase (the user is in plan mode)
1. `py -3 .claude/scripts/jira.py brief --last N` (`--open` for `rest`, or the listed keys). Drop Tasks that are already Done. If a blocker is outside the set and not Done, say so and propose an order or a smaller set.
2. Ranged reads only:
   - the rules files for the Tasks' `area:*` labels
   - the guide sections their acceptance criteria cite
   - the files you'll change
3. One compact plan of about 40 lines:
   - a table `Task | files | tests (incl. failure paths) | docs`
   - the commit order
   - the branch `<type>/SCRUM-<first>-<last>-<desc>`
   - the review tier (`git-workflow.md`)

   Then ExitPlanMode.

## Build phase (after approval)
1. `py -3 .claude/scripts/task.py start <all keys> --branch <branch> --comment "<≤5-line plan>"`.
2. For each Task, in order:
   1. Implement it.
   2. Run **only that area's tests**.
   3. Run `jira.py tick <key>`.
   4. `git commit` with its key.

   **No push between Tasks.** If the session must end mid-set, ask before pushing a backup.

## Finish phase (once for the whole set)
1. **Full local gate, once**, for the changed areas.
2. **Reviews by tier, on the combined diff, before pushing.** Fold fixes into their Task's commit with `--fixup` and autosquash.
3. `/dod-check`, then **one push** and **one PR** from `.github/pull_request_template.md`, titled with every key. Run `gh pr checks <n> --watch` in the background, then say the PR is ready to merge (Claude never merges). The Tasks stay In Progress until `/bulk done`.
