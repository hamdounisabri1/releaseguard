---
description: Check the current change against the Definition of Done
---

Check the current change against the Definition of Done in `.claude/rules/git-workflow.md`. Don't edit files or commit.

1. **Mechanical checks, one call:** `git diff --stat main...HEAD && git status --short && git diff --name-only main...HEAD`. Use the file list to decide which items below apply (no UI files → UI states ➖, no `alembic/versions/` → migration ➖, and so on). Only read the diff hunks for the items that apply.
2. **Mark each item** ✅ met, ❌ not met, or ➖ not applicable, with one line of evidence (file:line, test name, or what's missing):
   - Acceptance criteria, including permission-denied and failure paths
   - Backend permission check plus workspace scoping (cross-workspace → 404)
   - Tests added or updated (name them)
   - Alembic migration reversible and tested on a fresh DB
   - UI empty, loading, error and permission-denied states
   - Audit entries for state-changing actions
   - Docs in sync: only the "Keep the docs in sync" rows that match the changed files
   - Bug fix: regression test, plus a lesson only if `maintenance.md` §3 says so
   - New tools committed and documented
   - **Plan checkbox ticked on this branch** (`grep -n "\[x\] SCRUM-<n>" docs/PROJECT_PLAN.md`; if it's missing, run `jira.py tick`)
   - **Nothing left behind:** `git status` is clean or holds only changes meant for this PR
   - **Review tier** (`git-workflow.md`): the tier's reviews ran
3. **Print the result as the PR's `## Checklist`** (ticked or struck through), so it pastes straight into the PR body. End with **Ready / Not ready** and a short to-do list.
