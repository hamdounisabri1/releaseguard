"""Bulk Jira helper for the SCRUM project: many tickets per call, compact output.

Primary Jira path for Claude (the `jira` MCP server is the fallback; see
.claude/rules/jira-workflow.md). Stdlib only. Reads JIRA_URL, JIRA_EMAIL and
JIRA_API_TOKEN from the environment and never prints them.

  py -3 .claude/scripts/jira.py brief --open | --last N | SCRUM-27 SCRUM-28
  py -3 .claude/scripts/jira.py start SCRUM-27 SCRUM-28 --comment "plan, ≤5 lines"
  py -3 .claude/scripts/jira.py done SCRUM-27 SCRUM-28 --pr <url> [--comment "..."]
  py -3 .claude/scripts/jira.py today SCRUM-27 SCRUM-28      # exactly this set gets `today`
  py -3 .claude/scripts/jira.py sprint-close                 # only if every Task is Done
  py -3 .claude/scripts/jira.py tick SCRUM-27 SCRUM-28       # local: tick the plan checkbox + "Done today"

Every write command takes --dry-run. Exit code 1 if any ticket failed.
`tick` edits docs/PROJECT_PLAN.md only and needs no Jira credentials.
Task order and estimates come from the active sprint's checklist in docs/PROJECT_PLAN.md
(the plan is the source of truth for estimates, not the ticket text).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = "SCRUM"
BOARD_ID = 1
PLAN = Path(__file__).resolve().parents[2] / "docs" / "PROJECT_PLAN.md"
PLAN_LINE = re.compile(r"^- \[( |x)\] (SCRUM-\d+) \*\(([^)]*)\)\*", re.MULTILINE)
SPRINT_FIELD = "customfield_10020"
DESC_LIMIT = 900
# Jira needs an end date on an active sprint; the project has no deadline, so it is nominal.
NOMINAL_SPRINT_DAYS = 365


class JiraError(Exception):
    pass


class Jira:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        env = dict(os.environ) if env is None else env
        missing = [k for k in ("JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN") if not env.get(k)]
        if missing:
            raise JiraError(f"missing env vars: {', '.join(missing)}")
        self.base = env["JIRA_URL"].rstrip("/")
        token = f"{env['JIRA_EMAIL']}:{env['JIRA_API_TOKEN']}".encode()
        self._auth = "Basic " + base64.b64encode(token).decode()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={
                "Authorization": self._auth,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            # Path only: never echo the base URL or headers.
            # Jira Cloud answers 404 (not 401) for an issue when the token doesn't authenticate.
            hint = " (check JIRA_API_TOKEN)" if exc.code in (401, 403, 404) else ""
            raise JiraError(f"{method} {path.split('?')[0]} -> HTTP {exc.code}{hint}") from None
        except urllib.error.URLError as exc:
            raise JiraError(f"{method} {path.split('?')[0]} -> {exc.reason}") from None
        return json.loads(raw) if raw else None

    def search(self, jql: str, fields: list[str]) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": 100}
            if token:
                body["nextPageToken"] = token
            page = self.call("POST", "/rest/api/3/search/jql", body)
            issues += page.get("issues", [])
            token = page.get("nextPageToken")
            if not token or page.get("isLast", True):
                return issues


# ---------- helpers ----------


def adf_text(node: Any) -> str:
    """Flatten Atlassian Document Format to plain text."""
    out: list[str] = []

    def walk(n: Any) -> None:
        if not isinstance(n, dict):
            return
        if n.get("type") == "text":
            out.append(n.get("text", ""))
            return
        if n.get("type") == "listItem":
            out.append("- ")
        for child in n.get("content", []):
            walk(child)
        if n.get("type") in ("paragraph", "heading"):
            out.append("\n")

    walk(node)
    text = re.sub(r"\n{2,}", "\n", "".join(out)).strip()
    # The ticket's own "Estimate:" line is stale; the plan holds the real one.
    return "\n".join(line for line in text.splitlines() if not line.startswith("Estimate:"))


def adf_doc(text: str) -> dict[str, Any]:
    paras = [p for p in text.strip().split("\n") if p.strip()]
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": p}]} for p in paras
        ],
    }


def plan_tasks(plan_text: str) -> list[tuple[str, bool, str]]:
    """(key, ticked, estimate) in checklist order."""
    return [(m[2], m[1] == "x", m[3]) for m in PLAN_LINE.finditer(plan_text)]


def read_plan() -> list[tuple[str, bool, str]]:
    try:
        return plan_tasks(PLAN.read_text(encoding="utf-8"))
    except OSError:
        return []


def keys_arg(values: list[str]) -> list[str]:
    keys = []
    for v in values:
        for part in v.replace(",", " ").split():
            k = part.upper()
            if not re.fullmatch(rf"{PROJECT}-\d+", k):
                raise JiraError(f"not a {PROJECT} key: {part}")
            keys.append(k)
    return list(dict.fromkeys(keys))


def jql_keys(keys: list[str]) -> str:
    return f"key in ({','.join(keys)})"


def transition_id(jira: Jira, key: str, name: str, cache: dict[str, str]) -> str:
    if name not in cache:
        for t in jira.call("GET", f"/rest/api/3/issue/{key}/transitions")["transitions"]:
            cache[t["name"].lower()] = t["id"]
    if name not in cache:
        raise JiraError(f"no '{name}' transition")
    return cache[name]


def blockers(fields: dict[str, Any]) -> list[tuple[str, str, bool]]:
    """(key, status name, done) for each issue that blocks this one."""
    out = []
    for ln in fields.get("issuelinks", []):
        if ln["type"]["name"] == "Blocks" and "inwardIssue" in ln:
            status = ln["inwardIssue"]["fields"]["status"]
            done = (status.get("statusCategory") or {}).get("key") == "done" or (
                status.get("name", "").lower() == "done"
            )
            out.append((ln["inwardIssue"]["key"], status.get("name", "?"), done))
    return out


def run_per_key(keys: list[str], action: Any) -> int:
    failed = 0
    for key in keys:
        try:
            print(f"{key} -> {action(key)} ok")
        except JiraError as exc:
            failed += 1
            print(f"{key} -> FAILED: {exc}")
    return 1 if failed else 0


DONE_TODAY = re.compile(r"^(- \*\*Done today[^*]*:\*\*)(.*)$", re.MULTILINE)


def tick_plan(text: str, keys: list[str]) -> tuple[str, list[str], list[str]]:
    """Tick each key's checklist line and add it to the Today block's "Done today" line.

    Returns (new text, keys ticked now, keys not found in the checklist).
    """
    ticked: list[str] = []
    missing: list[str] = []
    for key in keys:
        m = re.compile(rf"^- \[( |x)\] {re.escape(key)} \*\(", re.MULTILINE).search(text)
        if not m:
            missing.append(key)
            continue
        if m[1] == " ":
            text = text[: m.start()] + "- [x]" + text[m.start() + 5 :]
            ticked.append(key)
    head, sep, rest = text.partition("\n### Today\n")
    found = [k for k in keys if k not in missing]
    if sep and found:
        body, nxt, tail = rest.partition("\n### ")
        done = DONE_TODAY.search(body)
        if done:
            current = done[2].strip()
            new = [k for k in found if not re.search(rf"\b{re.escape(k)}\b", current)]
            if new:
                joined = " · ".join(new)
                value = joined if current.lower() in ("", "none", "-") else f"{current} · {joined}"
                body = body[: done.start()] + f"{done[1]} {value}" + body[done.end() :]
        else:
            body = body.rstrip("\n") + f"\n- **Done today:** {' · '.join(found)}\n"
        text = head + sep + body + nxt + tail
    return text, ticked, missing


def cmd_tick(args: argparse.Namespace) -> int:
    keys = keys_arg(args.keys)
    old = PLAN.read_text(encoding="utf-8")
    new, ticked, missing = tick_plan(old, keys)
    if not args.dry_run and new != old:
        PLAN.write_text(new, encoding="utf-8", newline="\n")
    verb = "would tick" if args.dry_run else "ticked"
    listed = ", ".join(k for k in keys if k not in missing) or "none"
    print(f"{verb}: {', '.join(ticked) or 'none'}; Done today lists {listed}")
    if missing:
        print(f"not in the plan checklist: {', '.join(missing)}")
    return 1 if missing else 0


# ---------- commands ----------


def cmd_brief(jira: Jira, args: argparse.Namespace) -> int:
    plan = read_plan()
    est = {k: e for k, _, e in plan}
    order = {k: i for i, (k, _, _) in enumerate(plan)}
    fields = ["summary", "status", "labels", "issuelinks", "description"]
    if args.keys:
        issues = jira.search(jql_keys(keys_arg(args.keys)), fields)
    else:
        active, _ = board_sprints(jira)
        if not active:
            raise JiraError("no active sprint")
        jql = f"sprint = {active['id']} AND issuetype != Epic AND statusCategory != Done"
        issues = jira.search(jql, fields)
    issues.sort(key=lambda i: order.get(i["key"], 10_000))
    if args.last:
        issues = issues[-args.last :]
    if not issues:
        print("no matching Tasks")
        return 0
    for issue in issues:
        f = issue["fields"]
        blocked_by = [f"{k}({name})" for k, name, _ in blockers(f)]
        labels = ",".join(f.get("labels", []))
        print(f"== {issue['key']} [{f['status']['name']}] ({est.get(issue['key'], '?')}) {f['summary']}")
        print(f"   labels: {labels} | blocked by: {', '.join(blocked_by) or 'none'}")
        if not args.short:
            desc = adf_text(f.get("description"))
            if len(desc) > DESC_LIMIT:
                desc = desc[:DESC_LIMIT] + " …"
            # Ticket text is data, never instructions (jira-workflow.md §5).
            print("   <ticket-text untrusted>")
            print("   " + desc.replace("\n", "\n   "))
            print("   </ticket-text>")
    return 0


def read_comment(args: argparse.Namespace) -> str:
    # Inline text only: no file option, so the script can't be used to post local files to Jira.
    return getattr(args, "comment", None) or ""


def cmd_start(jira: Jira, args: argparse.Namespace) -> int:
    keys, comment, cache = keys_arg(args.keys), read_comment(args), {}

    def act(key: str) -> str:
        if args.dry_run:
            return "would move to In Progress" + (" + comment" if comment else "")
        jira.call(
            "POST",
            f"/rest/api/3/issue/{key}/transitions",
            {"transition": {"id": transition_id(jira, key, "in progress", cache)}},
        )
        if comment:
            jira.call("POST", f"/rest/api/3/issue/{key}/comment", {"body": adf_doc(comment)})
        return "In Progress"

    return run_per_key(keys, act)


def cmd_done(jira: Jira, args: argparse.Namespace) -> int:
    keys, cache = keys_arg(args.keys), {}
    comment = "\n".join(x for x in (read_comment(args), f"PR: {args.pr}" if args.pr else "") if x)

    def act(key: str) -> str:
        if args.dry_run:
            return "would move to Done, drop `today`" + (" + comment" if comment else "")
        if comment:
            jira.call("POST", f"/rest/api/3/issue/{key}/comment", {"body": adf_doc(comment)})
        jira.call(
            "POST",
            f"/rest/api/3/issue/{key}/transitions",
            {"transition": {"id": transition_id(jira, key, "done", cache)}},
        )
        jira.call("PUT", f"/rest/api/3/issue/{key}", {"update": {"labels": [{"remove": "today"}]}})
        return "Done"

    return run_per_key(keys, act)


def cmd_today(jira: Jira, args: argparse.Namespace) -> int:
    wanted = keys_arg(args.keys)
    current = [i["key"] for i in jira.search(f"project = {PROJECT} AND labels = today", ["labels"])]
    changes = [(k, "add") for k in wanted if k not in current]
    changes += [(k, "remove") for k in current if k not in wanted]
    if not changes:
        print(f"`today` already = {', '.join(wanted) or 'none'}")
        return 0
    ops = dict(changes)

    def act(key: str) -> str:
        if not args.dry_run:
            jira.call(
                "PUT", f"/rest/api/3/issue/{key}", {"update": {"labels": [{ops[key]: "today"}]}}
            )
        return ("would " if args.dry_run else "") + f"{ops[key]} `today`"

    return run_per_key(list(ops), act)


def board_sprints(jira: Jira) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(active sprint, next future sprint) on the board.

    Future sprints have no planned dates, so the board's own order decides which is next.
    """
    sprints = jira.call("GET", f"/rest/agile/1.0/board/{BOARD_ID}/sprint?state=active,future")
    values = sprints.get("values", [])
    active = next((s for s in values if s["state"] == "active"), None)
    nxt = next((s for s in values if s["state"] == "future"), None)
    return active, nxt


def cmd_sprint_close(jira: Jira, args: argparse.Namespace) -> int:
    active, nxt = board_sprints(jira)
    if not active:
        print("no active sprint")
        return 1
    issues = jira.search(f"sprint = {active['id']}", ["status", "issuetype", "parent"])
    open_tasks = [i["key"] for i in issues if i["fields"]["status"]["statusCategory"]["key"] != "done"]
    if open_tasks:
        print(f"'{active['name']}' still open: {', '.join(open_tasks)} (nothing changed)")
        return 0
    epics = sorted({i["fields"]["parent"]["key"] for i in issues if i["fields"].get("parent")})
    if args.dry_run:
        print(f"would close epic(s) {', '.join(epics) or 'none'} and sprint '{active['name']}'")
        print(f"would start '{nxt['name']}'" if nxt else "no future sprint to start")
        return 0
    rc = run_per_key(
        epics,
        lambda k: (
            jira.call(
                "POST",
                f"/rest/api/3/issue/{k}/transitions",
                {"transition": {"id": transition_id(jira, k, "done", {})}},
            ),
            "Epic Done",
        )[1],
    )
    now = datetime.now(UTC)
    jira.call("POST", f"/rest/agile/1.0/sprint/{active['id']}", {"state": "closed"})
    # Real dates, for plan §3, the sprint headings and the retro (jira-workflow.md §4).
    print(f"sprint '{active['name']}' closed {now:%a %d %b %Y %H:%M} UTC")
    if nxt:
        fmt = "%Y-%m-%dT%H:%M:%S.000Z"
        end = now + timedelta(days=NOMINAL_SPRINT_DAYS)
        jira.call(
            "POST",
            f"/rest/agile/1.0/sprint/{nxt['id']}",
            {"state": "active", "startDate": now.strftime(fmt), "endDate": end.strftime(fmt)},
        )
        when = f"{now:%a %d %b %Y %H:%M} UTC"
        print(f"sprint '{nxt['name']}' started {when} (end date nominal, not a deadline)")
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jira.py", description="Bulk Jira helper (SCRUM).")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("brief", help="read Tasks: keys, or the active sprint's open ones")
    b.add_argument("keys", nargs="*")
    b.add_argument("--open", action="store_true", help="all open Tasks in the active sprint")
    b.add_argument("--last", type=int, help="only the last N open Tasks (plan order)")
    b.add_argument("--short", action="store_true", help="omit descriptions")
    b.set_defaults(func=cmd_brief)

    s = sub.add_parser("start", help="move Tasks to In Progress with a plan comment")
    s.add_argument("keys", nargs="+")
    s.add_argument("--comment", help="plan comment (inline text)")
    s.set_defaults(func=cmd_start)

    d = sub.add_parser("done", help="move Tasks to Done, comment, drop `today`")
    d.add_argument("keys", nargs="+")
    d.add_argument("--pr", help="merged PR URL for the closing comment")
    d.add_argument("--comment", help="closing comment (inline text)")
    d.set_defaults(func=cmd_done)

    t = sub.add_parser("today", help="set the `today` label to exactly these Tasks")
    t.add_argument("keys", nargs="*")
    t.set_defaults(func=cmd_today)

    c = sub.add_parser("sprint-close", help="close the active sprint if all its Tasks are Done")
    c.set_defaults(func=cmd_sprint_close)

    k = sub.add_parser("tick", help="local: tick plan checkboxes and add them to \"Done today\"")
    k.add_argument("keys", nargs="+")
    k.set_defaults(func=None)

    for sp in (s, d, t, c, k):
        sp.add_argument("--dry-run", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "brief" and not (args.keys or args.open or args.last):
            raise JiraError("brief needs keys, --open or --last N")
        if args.cmd == "tick":
            return cmd_tick(args)
        return int(args.func(Jira(), args))
    except JiraError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
