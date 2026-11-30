# Maintenance rules: keep docs, tools and lessons current

Goal: the repository on GitHub always shows the **real, current** state of the project, including its rules, tools and lessons.

## 1. New skills, plugins and MCP servers are committed with the project
Follow [docs/AI_TOOLING.md § Adding a new tool](../../docs/AI_TOOLING.md#adding-a-new-tool) **in the same change**: install with project scope, review third-party files, keep the license, and update every list. Removing a tool removes it from all of them.

## 2. Keep the `.md` files current
- Use the "Keep the docs in sync" table in `CLAUDE.md` and update the doc **in the same change**.
- A doc that contradicts the code: fix the doc (or the code). Never leave them disagreeing.
- **Project knowledge lives in the repo, never in Claude's personal memory.** Rules, conventions and project facts go in `CLAUDE.md`, `.claude/rules/` or `docs/`.
- When a session that produced new knowledge ends, offer `/claude-md-management:revise-claude-md`.

## 3. Fixed bugs become regression tests, and sometimes rules
**Scope:** bugs found after a change reached `main`. Failures fixed while you're still working the same ticket don't count.
1. **Always add a regression test** that fails without the fix.
2. **Add a lesson only when the bug's *class* could recur** and a test alone won't stop it. Use `/lesson`, which appends it to `## Lessons learned` in the matching rules file: `- **<General rule, as an instruction>.** Why: <root cause>. (<YYYY-MM-DD>, <SCRUM-n or commit>)`. If a rule already covers it, sharpen that rule instead.
3. For a security bug, also run `/security-review` on the fix.
4. Mention the lesson in the commit body: `Lesson: added to .claude/rules/<file>.md`.

**Cap:** 8 lessons per rules file at most. At sprint end, promote recurring lessons into the rule body and delete the rest.

## 4. Deferred tools
`graphify` is installed but used **only from Sprint 4** (SCRUM-112), and only for questions that cross 3 or more modules or check an "only X does Y" invariant. Its rules are in [AI_TOOLING.md § graphify rules](../../docs/AI_TOOLING.md#graphify-rules). The always-on part:
- code pass only (`graphify update .`)
- never run `graphify install`, `graphify claude install` or `graphify hook install`
- never with `GEMINI_API_KEY` or `GOOGLE_API_KEY` set
- `graphify-out/` is never committed
