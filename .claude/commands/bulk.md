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
- publishes the GitHub release of every closed sprint that has none (after a sprint-close PR merges, run it again on that branch)

Report in 3 lines or fewer.

## No arguments: resume
If `py -3 .claude/scripts/task.py status` finds a saved plan for the current branch, continue the Build loop at `next` (or the Finish phase if `next: none`). The SessionStart hook prints the same status when a session starts, resumes, clears or compacts. Otherwise, ask which Tasks to run.

## Plan phase (the user is in plan mode)
1. `py -3 .claude/scripts/jira.py brief --last N` (`--open` for `rest`, or the listed keys). Drop Tasks that are already Done. If a blocker is outside the set and not Done, say so and propose an order or a smaller set (`task.py start` refuses it anyway).
2. Ranged reads only:
   - the rules files for the Tasks' `area:*` labels
   - the guide sections their acceptance criteria cite
   - the files you'll change
3. One compact plan of about 60 lines. Each builder agent reads it cold, so every row must stand on its own. **The builder's cost is its turns times its context, so the row does the exploring for it:**
   - a table `Task | files | tests (incl. failure paths) | docs | model · effort`. **Effort by tier:** `high` for a tier-3 Task, `medium` otherwise; raise one to `high` for tricky logic. Model: always `sonnet` (`opus` only when the user asks; `--allow-opus`).
   - in each row's files cell, a **`Reuse:`** line: 3 to 6 entries `path:start-end symbol(signature)` for the code the builder calls or mirrors, taken from what you already read. The builder starts there instead of reading whole files.
   - **at most 8 code files per row.** More means the Task is too big for one builder (SCRUM-119 touched 13 and cost 101 turns): propose splitting it in Jira before the plan. `task.py start --plan` refuses a row over 8 files, a row without `Reuse:`, or an opus row, unless `--allow-large` (reason in `--comment`) or `--allow-opus`.
   - the commit order (the keys in build order)
   - the branch `<type>/SCRUM-<first>[-<last>]-<desc>`
   - the expected review tier (`git-workflow.md`)
   - **last line, the literal start command** with this plan file's own path: `py -3 .claude/scripts/task.py start <keys> --branch <branch> --comment "<≤5-line plan>" --plan <path of this plan file>`

   Then ExitPlanMode. **The message just before it always ends with its own line: "Approve with **clear context**"** (`showClearContextOnPlanAccept`), so the build runs without the planning reads. Never skip that line; the user relies on it.

## Build loop (after approval, fully automatic)
**Never stop, pause or check in mid-run.** No status messages between Tasks, no "shall I continue". The build loop and the Finish phase run as one go, from the first builder to the open PR and the Try-it block. The only stops:
- the run is finished (pushed, PR open, CI watched, final message)
- a very important question or a decision that is the user's to make (scope change, a blocker no retry can clear, a refused `start`)
- the session still holds the planning reads (step 1)

1. Run the start command from the plan's last line. It refuses when a blocker isn't Done, or when the plan is over the builder budget: that is a decision, so report it and stop. It saves the plan read-only in the git dir (never committed), with the key order and a sha256. **Never edit the saved plan.** A scope change needs the user's OK and goes in the PR body.
   **Then check the context.** Approved with "clear context" (the session holds only the approved plan): go straight on to step 2. **The session still holds the planning reads** (jira briefs, code or doc reads, earlier questions above the approval): **stop before the first builder.** Commit any edit of your own first (`git status --porcelain` must be empty), then tell the user, as the message's last line: "Run `/clear`, then `/bulk`: it resumes from the saved plan." `/bulk` with no arguments continues at `next` (§ No arguments). Why: an orchestrator that kept its planning context cost 8 to 17M tokens per run in Sprint 2, and on 2026-12-20 the old "add a line, don't stop" let a heavy session start building.
2. For each key, in order, **one at a time** (they share one branch):
   1. Spawn `Agent(subagent_type="task-builder", description="Build <key>", prompt="Build <key> of the bulk run on <branch>. Run every command in the foreground with a time limit; no background commands.", effort=<the row's effort>)`, adding `model` only when the row names one other than `sonnet`.
   2. Wait for its completion notification. Don't poll it, and don't read its files or the diff. Keep its reply: its DoD line is evidence for `/dod-check`, and its **Try it** lines go into the PR and the final message.
   3. Check: `task.py status` shows the key as done **and** `git status --porcelain` is empty. If the reply says the agent is still "waiting on" background work, or the check fails because of it, don't go on: wait for it or stop it first (`TaskStop`). **Never run two test runs at once** (builders, the gate and reviewers share one test database), and start no gate while a builder's run is open.
   4. If the check fails, or the reply says "blocked": send **one** `SendMessage` to the same agent with the failure. If it still fails, spawn **one** fresh builder for that Task with the failure in its prompt. Only if that also fails, stop and report to the user (what's done, what failed, the replies): that is a real blocker.

   **No push between Tasks.** Never push mid-set, not even as a backup: the run's one push comes in the Finish phase.

## Finish phase (main session, once for the whole set)
1. `py -3 .claude/scripts/check.py tier`: the tier, the reviews, and whether `/security-review` is needed.
2. **In one message, in parallel:** `py -3 .claude/scripts/check.py gate` (Bash, `run_in_background`), the `release-safety-reviewer` agent (tier 3 only; it runs in the background) and `/code-review <the tier's level>`. Then `/security-review` if `tier` said yes. Review the combined diff, once.
3. Fix findings without asking, as `--fixup` commits on their Task's commit, then autosquash (it keeps the `Bulk-Task` trailers). Re-run `check.py gate`; don't run a second full review. When a tier-3 finding was fixed, `SendMessage` the fix-up diff to the same safety reviewer.
4. `/dod-check` (it starts from `check.py dod`), then **one push** and **one PR** from `.github/pull_request_template.md`, titled with every key. Its **How to test** section has one sub-heading per Task, from the builders' Try-it lines (and any fix made in review). Run `gh pr checks <n> --watch` in the background, then say the PR is ready to merge (Claude never merges). The Tasks stay In Progress until `/bulk done`.
5. **End that message with a "Try it yourself" block** (below): the setup in one line, then per Task where to go, as which role, the steps, the expected result and one failure check. A Task with nothing to click or call says so in one line, with the tests that cover it.
6. While CI runs and the user reviews, the next run can be planned in a new session (plan mode is read-only); its start waits until this PR is merged and finished.

## Try it yourself: the shared setup
So the user can check each Task by hand, as a developer or as an end user, before merging. Per-Task steps refer to this instead of repeating it.
- **Start the stack** on the PR branch: `docker compose -f infra/docker-compose.yml up -d --wait` (migrates and seeds). App: `http://localhost:3000`. API docs: `http://localhost:8000/docs`. Worker log: `docker compose -f infra/docker-compose.yml logs -f worker`.
- **Seeded logins** (workspace `acme`, password `releaseguard-dev`): `admin@example.com`, `developer@example.com`, `reviewer@example.com`, `viewer@example.com`, one per role. Role checks are tried by logging in as a different one.
- **Backend by curl.** Every unsafe method needs the session cookie **and** `Origin: http://localhost:3000` (`SITE_ORIGIN`), otherwise 403; Swagger's own origin is `:8000`, so use Swagger for GETs and curl for writes:
  ```bash
  curl -c rg.txt -H "Origin: http://localhost:3000" -H "Content-Type: application/json" \
    -d '{"email":"admin@example.com","password":"releaseguard-dev"}' http://localhost:8000/api/v1/auth/login
  curl -b rg.txt http://localhost:8000/api/v1/<path>
  curl -b rg.txt -H "Origin: http://localhost:3000" -H "Content-Type: application/json" -d '{...}' http://localhost:8000/api/v1/<path>
  ```
- Something that needs GitHub (a real installation, a dispatch, a webhook) says what it needs (`docs/GITHUB_APP_SETUP.md`) and what can still be seen without it.
