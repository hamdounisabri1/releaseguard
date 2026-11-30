"""Start and finish a Task (or a bulk set) in one call each: git + gh + jira.py.

  py -3 .claude/scripts/task.py start SCRUM-48 SCRUM-49 --branch feat/SCRUM-48-49-releases-ui \
      [--comment "plan, ≤5 lines"] [--dry-run]
  py -3 .claude/scripts/task.py finish [--branch <name>] [--comment "..."] [--dry-run]

start:  refuses a dirty tree (except the uncommitted "Today" edit in docs/PROJECT_PLAN.md),
        pulls main, creates the branch, commits the Today edit as its first commit, then
        `jira.py start` (In Progress + plan comment).
finish: refuses unless the branch's PR is MERGED (Claude never merges: the user does, by hand),
        then `jira.py done` for every key in the PR title and branch, switches to main, pulls,
        deletes the local branch (`-D`: rebase-merge rewrote its SHAs) and runs `jira.py
        sprint-close`, which changes nothing while any Task in the sprint is open.

Output is a few lines. Exit code 1 on any failure; git cleanup still runs if only Jira failed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PLAN_PATH = "docs/PROJECT_PLAN.md"
BRANCH = re.compile(r"^(feat|fix|chore|docs|test)/SCRUM-\d+(-\d+)?-[a-z0-9-]+$")
KEY = re.compile(r"SCRUM-\d+")

_spec = importlib.util.spec_from_file_location("rg_jira", HERE / "jira.py")
assert _spec and _spec.loader
jira = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("rg_jira", jira)
_spec.loader.exec_module(jira)


class TaskError(Exception):
    pass


def run(args: list[str]) -> str:
    """Run a command, return stdout; raise TaskError with the stderr tail on failure."""
    try:
        res = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=False)
    except OSError as exc:
        raise TaskError(f"{args[0]}: {exc}") from None
    if res.returncode != 0:
        tail = (res.stderr or res.stdout).strip().splitlines()[-3:]
        raise TaskError(f"`{' '.join(args[:3])}` failed: {' / '.join(tail)}")
    return res.stdout


def dirty_files() -> list[str]:
    out = run(["git", "status", "--porcelain", "--untracked-files=no"])
    return [line[3:].strip() for line in out.splitlines() if line.strip()]


def current_branch() -> str:
    return run(["git", "branch", "--show-current"]).strip()


def cmd_start(args: argparse.Namespace) -> int:
    keys = jira.keys_arg(args.keys)
    if not BRANCH.match(args.branch) or keys[0] not in args.branch:
        raise TaskError(f"branch must look like feat/{keys[0]}-<desc> (got {args.branch})")
    others = [f for f in dirty_files() if f != PLAN_PATH]
    if others:
        raise TaskError(f"uncommitted changes besides the Today block: {', '.join(others)}")
    plan_dirty = PLAN_PATH in dirty_files()
    steps = [
        ["git", "switch", "main"],
        ["git", "pull", "--ff-only"],
        ["git", "switch", "-c", args.branch],
    ]
    if plan_dirty:
        msg = f"docs(docs): {', '.join(keys)} today's plan"
        steps += [["git", "add", PLAN_PATH], ["git", "commit", "-q", "-m", msg]]
    if args.dry_run:
        for s in steps:
            print("would run: " + " ".join(s))
    else:
        for s in steps:
            run(s)
        print(f"on {args.branch} from main" + (" (Today block committed)" if plan_dirty else ""))
    jira_args = ["start", *keys] + (["--comment", args.comment] if args.comment else [])
    return int(jira.main(jira_args + (["--dry-run"] if args.dry_run else [])))


def merged_pr(branch: str) -> dict[str, Any] | None:
    out = run(
        ["gh", "pr", "list", "--head", branch, "--state", "merged", "--limit", "1",
         "--json", "number,url,title"]
    )
    prs = json.loads(out or "[]")
    return prs[0] if prs else None


def cmd_finish(args: argparse.Namespace) -> int:
    branch = args.branch or current_branch()
    if branch in ("", "main", "master"):
        raise TaskError("name the Task branch with --branch (you are on main)")
    pr = merged_pr(branch)
    if not pr:
        raise TaskError(f"no merged PR for {branch}: the user merges by hand first, then finish")
    keys = list(dict.fromkeys(KEY.findall(pr["title"]) + KEY.findall(branch)))
    if not keys:
        raise TaskError(f"no SCRUM key in PR #{pr['number']} title or branch")
    comment = args.comment or f"Merged in PR #{pr['number']}: {pr['title']}"
    dry = ["--dry-run"] if args.dry_run else []
    rc = int(jira.main(["done", *keys, "--pr", pr["url"], "--comment", comment, *dry]))
    steps = [["git", "switch", "main"], ["git", "pull", "--ff-only"]]
    local = run(["git", "branch", "--list", branch]).strip()
    if local:
        steps.append(["git", "branch", "-D", branch])
    if args.dry_run:
        for s in steps:
            print("would run: " + " ".join(s))
    else:
        for s in steps:
            run(s)
        print(f"main pulled; {branch} deleted" if local else "main pulled")
    if rc == 0:
        rc = int(jira.main(["sprint-close", *dry]))
    else:
        print("Jira not updated: fix the token, then `jira.py done` the keys and `sprint-close`")
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="task.py", description="Start or finish a Task.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="pull main, branch, commit the Today edit, jira start")
    s.add_argument("keys", nargs="+")
    s.add_argument("--branch", required=True)
    s.add_argument("--comment", help="plan comment (inline text)")
    s.set_defaults(func=cmd_start)
    f = sub.add_parser("finish", help="after the user merged: jira done, pull main, delete branch")
    f.add_argument("--branch", help="Task branch (default: the current branch)")
    f.add_argument("--comment", help="closing comment (default: PR number and title)")
    f.set_defaults(func=cmd_finish)
    for sp in (s, f):
        sp.add_argument("--dry-run", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (TaskError, jira.JiraError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
