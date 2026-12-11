# Sprint 4 retro: Health and rollback

- **Dates:** started Wed 9 Dec 2026, closed Fri 11 Dec 2026
- **Epic:** SCRUM-15 · **Tasks:** SCRUM-67 … 77, 112, 126, 139. All Done
- **Tag:** `v0.4.0` (offered after the close PR merges)
- **Demo:** not yet recorded

## Goal and result

**Goal:** a failed or unhealthy release can be replaced by an earlier known-good artifact.
**Result:** every planned Task landed, with GitHub and health URLs mocked in the automated tests. Health URLs go through one SSRF guard on save and before every probe. Verification now runs real health checks and ends a deployment Succeeded or Unhealthy. A rollback is a new deployment linked to the one it replaces, which is never modified. TaskFlow can build a bad release from a `vX.Y.Z-unhealthy` tag. The sprint's definition of done asks for a live run: deploy the bad release to production, see it end Unhealthy, roll back to the earlier digest and see health restored. No record of that run exists in the repository, so it counts as **not verified**.

| Tasks | What landed | PR |
|---|---|---|
| SCRUM-67, 68, 69, 70 | SSRF guard, `health_checks` and scheduled checks, verification from health checks, retention | #52 |
| SCRUM-71, 72, 77 | `rollback_service` with candidates and `POST /rollbacks`, check-now endpoint, rollback failure-path tests | #53 |
| SCRUM-126, 139 | Health URL test: endpoint and worker (`kind = 'test'` rows), then the Test button, editable health URL and checklist items | #54 |
| SCRUM-74, 75, 76, 112 | Environment health history and version comparison, rollback dialog, health checks tab and rollback links, graphify turned on with the invariants checked | #55 |
| SCRUM-73 | Unhealthy demo release from a `-unhealthy` tag (taskflow#4), tag rule documented here | #56 |

## What went well

- The sprint closed in three days with no bugs reported after merge.
- SCRUM-126 was split on 11 Dec, before planning, into the backend (SCRUM-126) and the UI (SCRUM-139), so each half fit one builder.
- SCRUM-77 linked to existing tests for the cases already covered (threshold, timeout, SSRF, retention) instead of duplicating them, and added only the rollback failure paths.
- graphify's first pass found no violation of the two invariants: only `deployment_service` sets `status`, and the API process makes no outbound calls.

## What didn't

- The live end-to-end runs are still not done. Sprint 4's rollback demo now sits on top of Sprint 2's dispatch and tracking and Sprint 3's approval gate, none of them run live.
- SCRUM-139 was added during the sprint (a split, not new scope), so the Tasks line in `CLAUDE.md` had to be updated mid-sprint.

## Findings to carry forward

- Do the three live runs before or early in Sprint 5. Its definition of done uses "the unhealthy TaskFlow deployment from S4", so the rollback demo is a prerequisite.
- Sprint 5 starts with `AIService` and the log sanitizer (SCRUM-78, 79). The sanitizer is tier 3 and triggers `/security-review` (`git-workflow.md`), so give it its own PR.
- The AI rules in `ai.md` load only for `services/ai*`, `schemas/ai*` and AI worker jobs: read them explicitly when planning SCRUM-78, before those files exist.

## Lessons

No pruning needed: no rules file is over the cap of 8 lessons.
