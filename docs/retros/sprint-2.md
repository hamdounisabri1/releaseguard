# Sprint 2 retro: Releases and tracking

- **Dates:** started Sat 28 Nov 2026, closed Tue 8 Dec 2026
- **Epic:** SCRUM-13 · **Tasks:** SCRUM-35 … 53, SCRUM-113 … 125 and bug SCRUM-138. All closed; SCRUM-125 was dropped, not built (ADR-0008 keeps deploy keys manual)
- **Tag:** `v0.2.0` (offered after the close PR merges)
- **Demo:** not yet recorded

## Goal and result

**Goal:** a real CI run in TaskFlow registers a release, ReleaseGuard deploys it to dev automatically and to staging on request, both are tracked live, and any user can connect their own repository from the UI.
**Result:** every planned Task except the dropped one landed, with GitHub mocked in the automated tests. The sprint's definition of done also asks for a live run (TaskFlow push to dev and staging, and a fresh repository connected from the UI). No record of that run exists in the repository, so it counts as **not verified**.

| Tasks | What landed | PR |
|---|---|---|
| SCRUM-36, 37, 41, 43 | Schema, worker, GitHub integration, release registration with OIDC | #26 |
| SCRUM-42, 44 … 47 | State machine, dispatch, webhooks, reconcile sweep, auto-deploy | #27 |
| SCRUM-51 … 53 | Network guard, transition and failure-path tests | #30 |
| SCRUM-35, 38 … 40 | TaskFlow app, workflows and deploy target | #31, #34 |
| SCRUM-48 … 50 | Releases, deployments with live timeline, Settings → GitHub | #32 |
| SCRUM-113 | Installation ownership check before activating | #35 |
| SCRUM-114, 117, 118 | ADR-0008, setup pull request templates, repository sync | #39 |
| SCRUM-115, 119, 124 | Repository API, setup pull request job, connect docs | #42 |
| SCRUM-116, 120, 123 | Repository picker, connection checklist, tests | #43 |
| SCRUM-138 | Bug: GitHub App settings and key mount in compose | #44 |
| SCRUM-121, 122 | Connect repository wizard and live checklist | #45 |

## What went well

- The installation ownership gap was filed as its own security Task (SCRUM-113) and closed before the repository listing was built on top of it.
- The workflow tooling (`task.py`, `check.py`, a fresh builder per Task) replaced manual lifecycle steps mid-sprint.

## What didn't

- The sprint grew while it ran: the repository picker and the connect-repository Tasks were added to it.
- The "Today" block in the plan went stale after 3 Dec.
- SCRUM-138 showed that the compose setup for the GitHub App had not been tried with real settings before it reached `main`.

## Findings to carry forward

- Do the live end-to-end run (above) early in Sprint 3; the approval gate builds on dispatch and run tracking.
- Sprint 3 starts with SCRUM-54; most of its other Tasks depend on it or on SCRUM-55.

## Lessons

No pruning needed: no rules file is over the cap of 8 lessons.
