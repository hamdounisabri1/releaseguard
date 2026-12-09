# Sprint 3 retro: Approval engine

- **Dates:** started Tue 8 Dec 2026, closed Wed 9 Dec 2026
- **Epic:** SCRUM-14 · **Tasks:** SCRUM-54 … 66. All Done
- **Tag:** `v0.3.0` (offered after the close PR merges)
- **Demo:** not yet recorded

## Goal and result

**Goal:** a production deployment **cannot** proceed without the required approval.
**Result:** every planned Task landed, with GitHub mocked in the automated tests. The approval decision, the move to Queued and the dispatch job are written in one transaction. Requests are refused when expired, stale, self-approved under `block_self_approval` or decided twice by one reviewer. The sprint's definition of done asks for a live run (a Developer requests production, it stays blocked until a Reviewer approves, the workflow is dispatched and the audit trail is visible). No record of that run exists in the repository, so it counts as **not verified**.

| Tasks | What landed | PR |
|---|---|---|
| SCRUM-54, 55, 56, 64 | `approval_decisions` and environment policy, `approval_service`, expiry sweep, permission tests | #47 |
| SCRUM-57, 58, 63, 65, 66 | `Idempotency-Key` and cancel, audit events, approver card and audit log page, stale/expired/409 and idempotency tests | #48 |
| SCRUM-60, 61, 62 | Request deployment dialog with production confirmation, approvals inbox, environment policy form | #49 |
| SCRUM-59 | TaskFlow `production` environment protection as a second layer (script in taskflow#3, docs here) | #50 |

## What went well

- The sprint closed in two days with no bugs reported after merge and no Tasks added while it ran.
- Bulk runs of three to five Tasks per PR, one fresh builder per Task, kept each PR to one review pass.
- SCRUM-59 recorded a decision instead of a vague "required reviewers if the plan allows": `main`-only deployment branches, no admin bypass on production, and no GitHub required reviewers, since ReleaseGuard is the approval step.

## What didn't

- The live end-to-end run carried from Sprint 2 still hasn't been done, and Sprint 3 adds a second one on top of it.
- Some Tasks ran in a different order from the plan (SCRUM-64 with the engine, SCRUM-59 last), so the Today block's "Next" line was out of date for most of the sprint.

## Findings to carry forward

- Do both live runs (Sprint 2's dispatch and tracking, Sprint 3's approval gate) before the Sprint 4 rollback demo, which depends on them.
- Sprint 4 starts with the SSRF guard (SCRUM-67); health checks (SCRUM-68), verification (SCRUM-69), the health URL Test (SCRUM-126) and the rollback demo all build on it.
- SCRUM-112 turns on graphify this sprint (code pass only, `maintenance.md` §4).

## Lessons

No pruning needed: no rules file is over the cap of 8 lessons.
