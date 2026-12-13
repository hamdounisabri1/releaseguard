"""Start and finish a Task (or a bulk set) in one call each: git + gh + jira.py.

  py -3 .claude/scripts/task.py start SCRUM-48 SCRUM-49 --branch feat/SCRUM-48-49-releases-ui \
      [--comment "plan, ≤5 lines"] [--plan <approved plan.md>] [--allow-large] [--allow-opus]
      [--dry-run]
  py -3 .claude/scripts/task.py status
  py -3 .claude/scripts/task.py finish [--branch <name>] [--comment "..."] [--dry-run]
  py -3 .claude/scripts/task.py release [--dry-run]

start:  refuses when a blocker outside the key set isn't Done in Jira (--ignore-blockers
        overrides; Jira unreachable → warning only), refuses a dirty tree (except the
        uncommitted "Today" edit in docs/PROJECT_PLAN.md), pulls main, creates the branch, commits the Today edit as its first commit, then
        `jira.py start` (In Progress + plan comment). With --plan, first lints it (`lint_plan`:
        each key's row has a `Reuse:` line, at most 8 code files, no opus builder; refuses before
        any git step), then saves a read-only copy of the
        approved plan in the git dir (`<git-dir>/rg-bulk/<branch>.md`, never committed) with a
        header (branch, ordered keys, date, sha256); it refuses to overwrite one, so the first
        approved plan of a bulk run is the one that stays.
status: the saved plan's path and `done | next | remaining`. A key is done when a commit on
        main..HEAD carries the trailer `Bulk-Task: <key>`. Exit 1 without a saved plan, 2 when
        the plan's sha256 no longer matches (someone edited it).
finish: refuses unless the branch's PR is MERGED (Claude never merges: the user does, by hand),
        then `jira.py done` for every key in the PR title and branch, switches to main, pulls,
        removes a clean linked worktree holding the branch (a dirty one, or running inside
        it, refuses before anything changes), deletes the local branch (`-D`: rebase-merge
        rewrote its SHAs) and runs `jira.py
        sprint-close`, which changes nothing while any Task in the sprint is open. It also
        deletes the branch's saved plan. Last, it does `release`.
release: every sprint that plan §3 shows as closed, with a version, gets its GitHub release
        (which creates the tag) on the merge commit of its `docs/sprint-<N>-close` PR. A
        sprint that already has a release is skipped, so a missed one is caught up on the
        next `finish`.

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
PLAN_FILE = HERE.parent.parent / PLAN_PATH
# A plan §3 row: | N Name | Epic | Started | Closed | `vX.Y.Z` |
SPRINT_ROW = re.compile(
    r"^\|\s*(\d+)\s+([^|]+?)\s*\|[^|]*\|[^|]*\|([^|]*)\|\s*`(v\d+\.\d+\.\d+)`\s*\|", re.MULTILINE
)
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


def fetch_blockers(keys: list[str]) -> list[str]:
    """`KEY ← BLOCKER (Status)` for every blocker outside the set that isn't Done."""
    client = jira.Jira()
    open_ = []
    for issue in client.search(jira.jql_keys(keys), ["issuelinks"]):
        for blocker, status, done in jira.blockers(issue["fields"]):
            if blocker not in keys and not done:
                open_.append(f"{issue['key']} ← {blocker} ({status})")
    return open_


def check_blockers(keys: list[str]) -> None:
    """Refuse to start a run whose blocker hasn't merged; Jira unreachable → warn only."""
    try:
        open_ = fetch_blockers(keys)
    except jira.JiraError as exc:
        print(f"warning: blockers not checked ({exc})", file=sys.stderr)
        return
    if open_:
        raise TaskError(
            f"blocked: {'; '.join(open_)}. Merge the blocker's PR and run `task.py finish` "
            "first, or pass --ignore-blockers"
        )


CODE_FILE = re.compile(r"`([^`\s]+\.(?:py|ts|tsx))`")
MAX_CODE_FILES = 8


def lint_plan(body: str, keys: list[str], allow_large: bool = False,
              allow_opus: bool = False) -> list[str]:
    """Problems that make a bulk plan expensive to build (token budget, bulk.md § Plan phase).

    Each key needs a table row `| KEY … | files | tests | docs | model · effort |` with a
    `Reuse:` line (the code the builder calls or mirrors, as path:start-end), at most
    MAX_CODE_FILES distinct code files in its files cell, and no opus builder.
    """
    rows: dict[str, list[str]] = {}
    for line in body.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        found = [k for k in keys if re.search(rf"\b{re.escape(k)}\b", cells[0])]
        if found and len(cells) >= 2:
            rows.setdefault(found[0], cells)
    problems = []
    for key in keys:
        cells = rows.get(key)
        if cells is None:
            problems.append(f"{key}: no plan table row")
            continue
        row = " | ".join(cells)
        if "Reuse:" not in row:
            problems.append(f"{key}: no `Reuse:` line (path:start-end of the code to call)")
        files = set(CODE_FILE.findall(cells[1]))
        if len(files) > MAX_CODE_FILES and not allow_large:
            problems.append(f"{key}: {len(files)} code files (max {MAX_CODE_FILES}): split the "
                            "Task in Jira, or --allow-large with the reason in --comment")
        if re.search(r"\bopus\b", cells[-1], re.I) and not allow_opus:
            problems.append(f"{key}: opus builder: use sonnet, or --allow-opus if the user asked")
    return problems


def cmd_start(args: argparse.Namespace) -> int:
    keys = jira.keys_arg(args.keys)
    if not BRANCH.match(args.branch) or keys[0] not in args.branch:
        raise TaskError(f"branch must look like feat/{keys[0]}-<desc> (got {args.branch})")
    if not args.ignore_blockers:
        check_blockers(keys)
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
        problems = lint_plan(plan_body, keys, args.allow_large, args.allow_opus)
        if problems:
            raise TaskError("the plan is over the builder budget:\n  " + "\n  ".join(problems))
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


def worktrees() -> list[tuple[str, str]]:
    """(path, branch) per worktree; the first one is the main checkout."""
    out: list[tuple[str, str]] = []
    for block in run(["git", "worktree", "list", "--porcelain"]).strip().split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines() if line)
        if "worktree" in fields:
            out.append((fields["worktree"], fields.get("branch", "").removeprefix("refs/heads/")))
    return out


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def linked_worktree(branch: str) -> str | None:
    """The linked worktree holding the branch, checked to be removable; None if there is none."""
    trees = worktrees()
    path = next((p for p, b in trees[1:] if b == branch), None)
    if path is None:
        return None
    if same_path(run(["git", "rev-parse", "--show-toplevel"]).strip(), path):
        raise TaskError(f"run task.py finish from the main checkout ({trees[0][0]}), not {path}")
    if run(["git", "-C", path, "status", "--porcelain"]).strip():
        raise TaskError(f"worktree {path} has uncommitted changes: clean it up first")
    return path


def remove_worktree(path: str) -> None:
    """`git worktree remove`; pnpm junctions can leave an ignored folder behind on Windows."""
    try:
        run(["git", "worktree", "remove", path])
    except TaskError:
        if any(same_path(p, path) for p, _ in worktrees()):
            raise
        print(f"note: leftover ignored files in {path}; delete the folder (rmdir /s /q on Windows)")


def closed_sprints() -> list[tuple[str, str, str]]:
    """(number, name, tag) for each sprint plan §3 shows as closed, oldest first."""
    if not PLAN_FILE.is_file():
        return []
    rows = SPRINT_ROW.findall(PLAN_FILE.read_text(encoding="utf-8"))
    return [(n, name, tag) for n, name, closed, tag in rows if closed.strip() not in ("", "open")]


def release_sprints(dry_run: bool) -> int:
    """Publish the missing GitHub release of every closed sprint. 1 if one couldn't be."""
    sprints = closed_sprints()
    if not sprints:
        return 0
    out = run(["gh", "release", "list", "--limit", "100", "--json", "tagName"])
    released = {r["tagName"] for r in json.loads(out or "[]")}
    rc, previous = 0, None
    for number, name, tag in sprints:
        if tag not in released:
            head = f"docs/sprint-{number}-close"
            out = run(["gh", "pr", "list", "--head", head, "--state", "merged", "--limit", "1",
                       "--json", "mergeCommit"])
            prs = json.loads(out or "[]")
            if not prs:
                print(f"no release for {tag}: no merged PR from {head}")
                rc = 1
                continue
            cmd = ["gh", "release", "create", tag, "--target", prs[0]["mergeCommit"]["oid"],
                   "--title", f"{tag}: Sprint {number}, {name}", "--generate-notes"]
            if previous:
                cmd += ["--notes-start-tag", previous]
            if dry_run:
                print("would run: " + " ".join(cmd))
            else:
                run(cmd)
                print(f"released {tag}")
        previous = tag
    return rc


def cmd_release(args: argparse.Namespace) -> int:
    return release_sprints(args.dry_run)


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
    tree = linked_worktree(branch)  # refuses before anything changes
    comment = args.comment or f"Merged in PR #{pr['number']}: {pr['title']}"
    dry = ["--dry-run"] if args.dry_run else []
    rc = int(jira.main(["done", *keys, "--pr", pr["url"], "--comment", comment, *dry]))
    steps = [["git", "switch", "main"], ["git", "pull", "--ff-only"]]
    local = run(["git", "branch", "--list", branch]).strip()
    if tree:
        steps.append(["git", "worktree", "remove", tree])
    if local:
        steps.append(["git", "branch", "-D", branch])
    if args.dry_run:
        for s in steps:
            print("would run: " + " ".join(s))
    else:
        for s in steps:
            if s[:3] == ["git", "worktree", "remove"]:
                remove_worktree(s[3])
            else:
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
    try:
        rc = release_sprints(args.dry_run) or rc
    except TaskError as exc:
        print(f"release not published: {exc}; run `task.py release`")
        rc = 1
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="task.py", description="Start or finish a Task.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="pull main, branch, commit the Today edit, jira start")
    s.add_argument("keys", nargs="+")
    s.add_argument("--branch", required=True)
    s.add_argument("--comment", help="plan comment (inline text)")
    s.add_argument("--plan", help="approved plan file to save read-only for the bulk run")
    s.add_argument("--ignore-blockers", action="store_true",
                   help="start even if a blocker outside the set isn't Done")
    s.add_argument("--allow-large", action="store_true",
                   help=f"accept a plan row with more than {MAX_CODE_FILES} code files")
    s.add_argument("--allow-opus", action="store_true",
                   help="accept an opus builder row (only when the user asked for it)")
    s.set_defaults(func=cmd_start)
    st = sub.add_parser("status", help="saved bulk plan: done | next | remaining (read-only)")
    st.set_defaults(func=cmd_status)
    f = sub.add_parser("finish", help="after the user merged: jira done, pull main, delete branch")
    f.add_argument("--branch", help="Task branch (default: the current branch)")
    f.add_argument("--comment", help="closing comment (default: PR number and title)")
    f.set_defaults(func=cmd_finish)
    r = sub.add_parser("release", help="publish the GitHub release of every closed sprint")
    r.set_defaults(func=cmd_release)
    for sp in (s, f, r):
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
