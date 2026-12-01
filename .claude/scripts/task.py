"""Start and finish a Task (or a bulk set) in one call each: git + gh + jira.py.

  py -3 .claude/scripts/task.py start SCRUM-48 SCRUM-49 --branch feat/SCRUM-48-49-releases-ui \
      [--comment "plan, ≤5 lines"] [--plan <approved plan.md>] [--dry-run]
  py -3 .claude/scripts/task.py status
  py -3 .claude/scripts/task.py finish [--branch <name>] [--comment "..."] [--dry-run]

start:  refuses a dirty tree (except the uncommitted "Today" edit in docs/PROJECT_PLAN.md),
        pulls main, creates the branch, commits the Today edit as its first commit, then
        `jira.py start` (In Progress + plan comment). With --plan, saves a read-only copy of the
        approved plan in the git dir (`<git-dir>/rg-bulk/<branch>.md`, never committed) with a
        header (branch, ordered keys, date, sha256); it refuses to overwrite one, so the first
        approved plan of a bulk run is the one that stays.
status: the saved plan's path and `done | next | remaining`. A key is done when a commit on
        main..HEAD carries the trailer `Bulk-Task: <key>`. Exit 1 without a saved plan, 2 when
        the plan's sha256 no longer matches (someone edited it).
finish: refuses unless the branch's PR is MERGED (Claude never merges: the user does, by hand),
        then `jira.py done` for every key in the PR title and branch, switches to main, pulls,
        deletes the local branch (`-D`: rebase-merge rewrote its SHAs) and runs `jira.py
        sprint-close`, which changes nothing while any Task in the sprint is open. It also
        deletes the branch's saved plan.

Output is a few lines. Exit code 1 on any failure; git cleanup still runs if only Jira failed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PLAN_PATH = "docs/PROJECT_PLAN.md"
BRANCH = re.compile(r"^(feat|fix|chore|docs|test)/SCRUM-\d+(-\d+)?-[a-z0-9-]+$")
KEY = re.compile(r"SCRUM-\d+")
TRAILER = "Bulk-Task"
HEADER_END = "-->\n"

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


def plan_path(branch: str) -> Path:
    """The saved bulk plan for a branch, inside the git dir (worktree-safe, never committed)."""
    base = Path(run(["git", "rev-parse", "--git-path", "rg-bulk"]).strip())
    return base / (branch.replace("/", "_") + ".md")


def _sha(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def save_plan(dest: Path, body: str, branch: str, keys: list[str]) -> None:
    header = (
        "<!-- rg-bulk plan: read-only. Saved by task.py start, deleted by task.py finish.\n"
        f"branch: {branch}\nkeys: {' '.join(keys)}\nsaved: {dt.date.today().isoformat()}\n"
        f"sha256: {_sha(body)}\n{HEADER_END}"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(header + body, encoding="utf-8", newline="\n")
    os.chmod(dest, stat.S_IREAD)


def read_plan(path: Path) -> tuple[dict[str, str], bool]:
    """Header fields, and whether the body still matches its sha256."""
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition(HEADER_END)
    if not sep:
        return {}, False
    meta = dict(
        (k.strip(), v.strip())
        for k, _, v in (line.partition(":") for line in head.splitlines()[1:])
        if v
    )
    return meta, meta.get("sha256") == _sha(body)


def remove_plan(path: Path) -> None:
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    path.unlink()


def done_keys() -> list[str]:
    out = run(["git", "log", "main..HEAD", f"--format=%(trailers:key={TRAILER},valueonly)"])
    return KEY.findall(out)


def cmd_status(args: argparse.Namespace) -> int:
    branch = current_branch()
    path = plan_path(branch)
    if not path.is_file():
        print(f"no saved bulk plan for {branch}")
        return 1
    meta, intact = read_plan(path)
    keys = meta.get("keys", "").split()
    done = set(done_keys())
    remaining = [k for k in keys if k not in done]
    nxt = remaining[0] if remaining else "none (all built: run the Finish phase)"
    print(f"bulk plan: {path.as_posix()} (branch {branch}, saved {meta.get('saved', '?')})")
    print(
        f"done: {' '.join(k for k in keys if k in done) or '-'} | next: {nxt}"
        f" | remaining: {' '.join(remaining) or '-'}"
    )
    if not intact:
        print("warning: the saved plan was edited (sha256 mismatch): stop and ask the user",
              file=sys.stderr)
        return 2
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    keys = jira.keys_arg(args.keys)
    if not BRANCH.match(args.branch) or keys[0] not in args.branch:
        raise TaskError(f"branch must look like feat/{keys[0]}-<desc> (got {args.branch})")
    plan_body = dest = None
    if args.plan:
        try:
            plan_body = Path(args.plan).read_text(encoding="utf-8")
        except OSError as exc:
            raise TaskError(f"cannot read --plan: {exc}") from None
        if not plan_body.strip():
            raise TaskError("--plan is empty")
        dest = plan_path(args.branch)
        if dest.exists():
            raise TaskError(f"a plan is already saved for {args.branch} ({dest.as_posix()})")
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
    if dest is not None and plan_body is not None:
        if args.dry_run:
            print(f"would save the plan (read-only) to {dest.as_posix()}")
        else:
            save_plan(dest, plan_body, args.branch, keys)
            print(f"plan saved (read-only): {dest.as_posix()}")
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
    saved = plan_path(branch)
    if saved.is_file():
        if args.dry_run:
            print(f"would delete the saved plan {saved.as_posix()}")
        else:
            remove_plan(saved)
            print("saved bulk plan deleted")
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
    s.add_argument("--plan", help="approved plan file to save read-only for the bulk run")
    s.set_defaults(func=cmd_start)
    st = sub.add_parser("status", help="saved bulk plan: done | next | remaining (read-only)")
    st.set_defaults(func=cmd_status)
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
