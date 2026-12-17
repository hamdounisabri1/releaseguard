# Sprint 5 retro: AI assistant

- **Dates:** started Fri 11 Dec 2026, closed Thu 17 Dec 2026
- **Epic:** SCRUM-16 · **Tasks:** SCRUM-78 … 92, 140, 141, 142. All Done
- **Tag:** `v0.5.0` (published by `task.py finish` after the close PR merges)
- **Demo:** not yet recorded

## Goal and result

**Goal:** a failed deployment shows a useful AI explanation without controlling any operations.
**Result:** every planned Task landed, with the AI provider and GitHub mocked in the automated tests. `AIService` sits behind one provider-neutral interface with an Anthropic adapter and turns into a no-op when `AI_API_KEY` is unset. Logs reach the provider only through the sanitizer, inside an untrusted-data prompt, and an answer that fails the Pydantic schema is stored as "unavailable". Analysis runs as an `ai_analysis` worker job enqueued on Failed or Unhealthy, so a deployment never waits on it, and the deployment page shows the result as an "AI-generated hypothesis" with in-progress, unavailable and retry states. Release details can generate AI release notes. The sprint's definition of done asks for a live run: the unhealthy TaskFlow deployment from Sprint 4 shows a sensible explanation, and everything else works with AI disabled. The second half is covered by tests (SCRUM-92); no record of the live run exists in the repository, so the first half counts as **not verified**.

| Tasks | What landed | PR |
|---|---|---|
| SCRUM-78, 79, 81, 83, 82, 91 | `AIService` and the Anthropic adapter, log sanitizer, untrusted-data prompt, `ai_failure_reports`, response schema, sanitizer and schema tests | #59 |
| SCRUM-80, 140 | Failed job logs fetched straight into the sanitizer; bug fix: the connection checklist shows progress and actions | #60 |
| SCRUM-84, 86, 87, 92, 85 | `AIService` methods, the `ai_analysis` job, analysis endpoints (Viewers can't request), timeout and prompt-injection tests, `compare_deployment_failures` | #61 |
| SCRUM-88, 90 | AI analysis panel on failed deployments, in-progress polling and role-gated retry | #63 |
| SCRUM-141, 142, 89 | AI release notes: table and job, `GET`/`POST /releases/{id}/release-notes`, "Generate release notes" on release details | #64 |

## What went well

- Five PRs closed seventeen Tasks plus a bug in six days, with the AI boundary held throughout: the API never calls the provider, and no AI output reaches a command, ref or target.
- Security-heavy Tasks went first: the sanitizer and the prompt (tier 3, `/security-review`) landed in the foundation PR before any feature used them.
- SCRUM-89 was found to have no backend while planning and was split (SCRUM-141, 142) before building, so each part fit one builder.
- Bulk runs now go uninterrupted from the first builder to the open PR (#62), which removed the check-ins between Tasks.

## What didn't

- The live end-to-end runs are still not done. Sprint 5's definition of done depends on Sprint 4's unhealthy deployment, which depends on Sprints 2 and 3, none of them run live.
- Two Tasks were added during the sprint (SCRUM-140, a bug, and the SCRUM-141/142 split), so the Tasks line in `CLAUDE.md` changed mid-sprint again.
- SCRUM-89 was sized at 15 min as a web-only Task with no backend behind it. A sizing check should look for the endpoint a UI Task calls.

## Findings to carry forward

- Sprint 6 ends with a live demo on the VPS, so the deferred live runs (dispatch, approval, rollback, AI analysis) will all be exercised there. Schedule them as soon as SCRUM-93, 94 and 96 have the instance up, not at the very end.
- When planning a frontend Task, check that the endpoint it needs exists (`types/api.ts`); if not, split the backend out before the plan, as with SCRUM-89.
- Self-hosting (SCRUM-127…136) changes where secrets live: ADR-0009 (SCRUM-127) updates `security.md` and should land before the store it describes (SCRUM-128). Plan it as its own tier-3 run with `/security-review`.

## Lessons

No pruning needed: no rules file is over the cap of 8 lessons. Two were added this sprint: `frontend.md` (no spinner for a step that waits on the user, SCRUM-140) and `database.md` (`JSONB(none_as_null=True)` for nullable JSONB, folded into the append-only rule, SCRUM-83).
