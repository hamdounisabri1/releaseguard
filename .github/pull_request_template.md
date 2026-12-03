<!--
PR title = Conventional Commit with the Jira key. PRs are rebase-merged, so every commit
lands on main as is: each one needs its own Conventional Commit message with the key.
  feat(api): SCRUM-12 block self-approval when policy enabled
Scopes: api · web · worker · db · github · ai · infra · docs
-->

**Jira:** SCRUM-<!-- n -->

## What & why
<!-- What changed and why. Link the ADR or guide section if a decision is involved. -->

## How to test
<!-- How to try it by hand on the local stack (setup and seeded logins: .claude/commands/bulk.md § Try it yourself).
One sub-heading per Task: where (page + button, endpoint + body, or worker log/row), as which role,
the steps, the expected result, and at least one failure path (wrong role, invalid input, conflict).
Internal-only Task: say so and name the tests that cover it. -->

## Checklist
<!-- Paste the /dod-check output here: tick what's met, strike through (~~item~~) what doesn't apply. -->
- [ ] Tests cover the happy path **and** failure paths (permission denied, invalid input, conflicts)
- [ ] Backend permission check + workspace scoping (another workspace → 404)
- [ ] No secrets, tokens or cookies in code, logs, fixtures or the frontend bundle
- [ ] Alembic migration reversible and tested on a fresh database
- [ ] State-changing actions write audit entries
- [ ] UI has empty, loading, error and permission-denied states
- [ ] Docs in sync
- [ ] Plan checkbox ticked in this PR (`jira.py tick`)
- [ ] Bug fix: regression test (+ lesson if the class can recur)
- [ ] Reviews for the change's tier (`git-workflow.md` § Pull requests and review tiers)
- [ ] Screenshots (if UI)
