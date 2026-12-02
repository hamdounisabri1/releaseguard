# Jira planning reference

Read this before you create Jira issues, links or sprints, assign issues, or plan sprints up front (`/to-tickets`). The day-to-day rules are in [`.claude/rules/jira-workflow.md`](../.claude/rules/jira-workflow.md). This file isn't loaded automatically.

## Hierarchy
| Jira type | Maps to | Example |
|---|---|---|
| **Sprint** (board sprint on `SCRUM board`, id 1) | One sprint; holds all its Tasks. No planned dates: it runs until its Tasks are Done | `Sprint 1: Foundation` |
| **Epic** | One sprint (groups its Tasks) | `Sprint 1: Foundation` |
| **Task** | One item from the sprint checklist in `docs/PROJECT_PLAN.md` (≤ 2 h) | `Auth: argon2, sessions, login/logout/me` |
| **Sub-task** | An optional step inside a Task | `Write cross-workspace isolation test` |
| **Task** labelled `type:bug` | Anything found broken during work | `Bug: Viewer can edit environment settings` |

The project has no Bug issue type (team-managed projects can't add one through the API). Find bugs with `labels = "type:bug"`.

**Assignee:** assign every issue to the project owner as soon as it's created. The owner is the account behind the Jira credentials; `GET /rest/api/3/myself` gives its `accountId`. The MCP server's `jira_update_issue` silently ignores `assignee`, so assign through REST with `PUT /rest/api/3/issue/{key}/assignee` and `{"accountId": "…"}`, then read the issue back to confirm.

**Labels:**
- `area:api|web|worker|db|github|ai|infra|docs`
- `type:*`
- `sprint:N`
- `p0|p1|p2`
- the daily `today` label

Check the transition ids (`jira_get_transitions`) before you transition an issue through the MCP server.

**MCP server:** `mcp-atlassian` in `.mcp.json`, with tools named `jira_*`. It maps `JIRA_EMAIL` to its `JIRA_USERNAME` and exposes no tools without it. The `jira-integration` skill is reference material only: its REST examples need `jq` and use the retired `/rest/api/3/search` endpoint.

## Definition of Ready
A ticket is Ready when it has all of these:
- a goal
- acceptance criteria, **including failure paths**
- area labels
- no blocking dependencies
- an estimate of **2 h or less**

## Up-front planning: every sprint at once
- **Placement:** a Task added later goes into the sprint whose area and blockers it fits, in dependency order, and is ranked in place on the board (`PUT /rest/agile/1.0/issue/rank` with `rankAfterIssue`), not appended at the end.
- **Jira first, for the whole project.** Before Sprint 1's work begins, create all of this in one pass:
  - one Epic per sprint (Sprints 1–6; Sprint 0 is Epic SCRUM-5)
  - one Task per checkbox in each sprint's checklist in `PROJECT_PLAN.md`
  - one board sprint per sprint

  Sub-checkboxes become acceptance criteria of their parent Task, not separate Tasks.
- **Only tasks from the plan.** Work found later is added as it turns up (`jira-workflow.md` §3).
- **What a Task needs:** a goal, acceptance criteria including failure paths, labels and an estimate of 2 h or less (split anything bigger). The estimate goes next to the checkbox, for example `SCRUM-19 *(2 h)*`.
- **Show the full proposed list for every sprint and wait for approval** before you create anything. That one approval covers the bulk creation.
- After approval:
  1. Create the Epics and Tasks in dependency order, with parent = the sprint's Epic. Then add a **Blocks** link for each dependency. No Sub-tasks yet.
  2. Assign every issue to the owner.
  3. Create one board sprint per Epic: `jira_create_sprint` on board 1 with the same name and the goal, **without dates** (`jira.py sprint-close` sets the start when the sprint begins; the real dates are recorded in plan §3). Then run `jira_add_issues_to_sprint`. Only the current sprint is active; the rest stay *future*.
  4. Put each key next to its checkbox in `PROJECT_PLAN.md` and each Epic key next to its sprint heading. These are the only file changes during planning.
- **No code during planning:** no scaffolding, dependencies, branches or commits.
- If the plan changes later, update Jira and `PROJECT_PLAN.md` together.

### Using `/to-tickets`
`/to-tickets` drafts the Tasks. The user runs it, and this section overrides the skill where the two differ:
- **Source:** the sprint checklists, one Task per checkbox, plus the guide and ADRs for context. Split a checkbox only if it's over 2 h.
- **Tracker:** Jira `SCRUM` through the `jira` MCP server. No `.scratch/` files and no GitHub issues.
- **Body:** the skill's issue template (What to build, Acceptance criteria including failure paths, Blocked by). Don't use its `ready-for-agent` label.
- **Blocking edges:** Jira **Blocks** links, created after the Tasks.
- **Quiz step:** the skill's "quiz the user" step is the approval above.
