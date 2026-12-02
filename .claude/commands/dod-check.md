---
description: Check the current change against the Definition of Done
---

Check the current change against the Definition of Done in `.claude/rules/git-workflow.md`. Don't edit files or commit.

1. **Mechanical checks, one call:** `py -3 .claude/scripts/check.py dod`. It prints the PR's `## Checklist`:
   - the items it can decide (plan ticks, clean tree, tests changed with code, models without a migration under `backend/migrations/versions/`, docs gaps) and the not-applicable ones
   - the review tier
   - `[?]` on the items that need judgment

   Exit 1 means a mechanical item failed: fix it (for a missing tick, `jira.py tick`).
2. **Judge each `[?]` item** with one line of evidence (file:line, test name, or what's missing):
   - acceptance criteria, including permission-denied and failure paths
   - permission check plus workspace scoping (cross-workspace → 404)
   - no secrets
   - migration reversible (`check.py gate` ran the round trip)
   - audit entries
   - UI states
   - docs in sync
   - bug-fix lesson (`maintenance.md` §3)
   - the tier's reviews ran

   **Evidence first, reading last:** in a `/bulk` run, use the builders' DoD reply lines and the review verdicts. Read a diff hunk only for an item none of them covers.
3. **Print the result as the PR's `## Checklist`** (ticked or struck through), so it pastes straight into the PR body. End with **Ready / Not ready** and a short to-do list.
