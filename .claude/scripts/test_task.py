"""Tests for task.py (run: uv run --no-project --with pytest pytest .claude/scripts).

No git, gh or network: `task.run` and the Jira entry point are replaced by fakes.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location("task_cli", Path(__file__).with_name("task.py"))
assert spec and spec.loader
task = importlib.util.module_from_spec(spec)
sys.modules["task_cli"] = task
spec.loader.exec_module(task)

BRANCH = "feat/SCRUM-48-49-releases-ui"
PR = {"number": 30, "url": "https://example.invalid/pull/30",
      "title": "feat(web): SCRUM-48, SCRUM-49 releases and deployments UI"}


class Fake:
    def __init__(self, status: str = "", merged: list[dict[str, Any]] | None = None,
                 local: bool = True, jira_rc: int = 0) -> None:
        self.cmds: list[list[str]] = []
        self.jira: list[list[str]] = []
        self.status, self.merged, self.local, self.jira_rc = status, merged, local, jira_rc
        self.git_dir = Path(".")
        self.trailers = ""
        self.worktrees = "worktree D:/rg\nHEAD abc\nbranch refs/heads/main\n"
        self.toplevel = "D:/rg"
        self.tree_status = ""
        self.remove_error: str | None = None

    def run(self, args: list[str]) -> str:
        self.cmds.append(args)
        if args[:3] == ["git", "worktree", "list"]:
            return self.worktrees
        if args[:3] == ["git", "worktree", "remove"] and self.remove_error:
            if "busy" in self.remove_error:  # still registered: a real failure
                raise task.TaskError(self.remove_error)
            self.worktrees = "worktree D:/rg\nHEAD abc\nbranch refs/heads/main\n"
            raise task.TaskError(self.remove_error)
        if args[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return self.toplevel + "\n"
        if args[:2] == ["git", "-C"]:
            return self.tree_status
        if args[:2] == ["git", "status"]:
            return self.status
        if args[:3] == ["git", "branch", "--show-current"]:
            return BRANCH + "\n"
        if args[:3] == ["git", "branch", "--list"]:
            return f"  {BRANCH}\n" if self.local else ""
        if args[:3] == ["gh", "pr", "list"]:
            return json.dumps(self.merged or [])
        if args[:3] == ["git", "rev-parse", "--git-path"]:
            return str(self.git_dir / args[3]) + "\n"
        if args[:2] == ["git", "log"]:
            return self.trailers
        return ""

    def jira_main(self, argv: list[str]) -> int:
        self.jira.append(argv)
        return self.jira_rc if argv[0] == "done" else 0


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Fake:
    f = Fake()
    f.git_dir = tmp_path / ".git"
    monkeypatch.setattr(task, "run", f.run)
    monkeypatch.setattr(task.jira, "main", f.jira_main)
    monkeypatch.setattr(task, "fetch_blockers", lambda keys: [])
    monkeypatch.setattr(task, "PLAN_FILE", tmp_path / "PROJECT_PLAN.md")
    return f


# --- blocker guard ---

def test_start_refuses_an_open_blocker(fake: Fake, monkeypatch: pytest.MonkeyPatch,
                                       capsys: Any) -> None:
    monkeypatch.setattr(task, "fetch_blockers", lambda keys: ["SCRUM-49 ← SCRUM-47 (In Progress)"])
    assert task.main(["start", "SCRUM-48", "SCRUM-49", "--branch", BRANCH]) == 1
    assert "SCRUM-47 (In Progress)" in capsys.readouterr().err
    assert fake.jira == [] and not any(c[1] == "switch" for c in fake.cmds)
    assert task.main(["start", "SCRUM-48", "SCRUM-49", "--branch", BRANCH,
                      "--ignore-blockers"]) == 0


def test_blockers_inside_the_set_or_done_are_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    def link(key: str, status: str, cat: str) -> dict[str, Any]:
        return {"type": {"name": "Blocks"}, "inwardIssue": {
            "key": key, "fields": {"status": {"name": status, "statusCategory": {"key": cat}}}}}

    issues = [{"key": "SCRUM-49", "fields": {"issuelinks": [
        link("SCRUM-48", "To Do", "new"), link("SCRUM-40", "Done", "done"),
        link("SCRUM-47", "In Progress", "indeterminate")]}}]

    class Client:
        def search(self, jql: str, fields: list[str]) -> list[dict[str, Any]]:
            return issues

    monkeypatch.setattr(task.jira, "Jira", Client)
    assert task.fetch_blockers(["SCRUM-48", "SCRUM-49"]) == ["SCRUM-49 ← SCRUM-47 (In Progress)"]


def test_start_warns_and_continues_when_jira_is_down(fake: Fake, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: Any) -> None:
    def down(keys: list[str]) -> list[str]:
        raise task.jira.JiraError("POST /rest/api/3/search/jql -> HTTP 401")

    monkeypatch.setattr(task, "fetch_blockers", down)
    assert task.main(["start", "SCRUM-48", "--branch", "feat/SCRUM-48-releases"]) == 0
    assert "blockers not checked" in capsys.readouterr().err


# --- finish with a linked worktree ---

LINKED = "worktree D:/rg\nHEAD abc\nbranch refs/heads/main\n\n" \
         f"worktree D:/rg-48\nHEAD def\nbranch refs/heads/{BRANCH}\n"


def test_finish_removes_a_clean_worktree_before_deleting_the_branch(fake: Fake) -> None:
    fake.merged, fake.worktrees = [PR], LINKED
    assert task.main(["finish"]) == 0
    remove = fake.cmds.index(["git", "worktree", "remove", "D:/rg-48"])
    assert remove < fake.cmds.index(["git", "branch", "-D", BRANCH])


def test_finish_refuses_a_dirty_worktree_before_any_change(fake: Fake, capsys: Any) -> None:
    fake.merged, fake.worktrees, fake.tree_status = [PR], LINKED, " M backend/app/x.py\n"
    assert task.main(["finish"]) == 1
    assert "uncommitted changes" in capsys.readouterr().err
    assert fake.jira == [] and not any(c[:2] == ["git", "switch"] for c in fake.cmds)


def test_finish_refuses_to_run_inside_the_worktree(fake: Fake, capsys: Any) -> None:
    fake.merged, fake.worktrees, fake.toplevel = [PR], LINKED, "D:/rg-48"
    assert task.main(["finish"]) == 1
    assert "main checkout (D:/rg)" in capsys.readouterr().err
    assert fake.jira == []


def test_finish_tolerates_leftover_ignored_files(fake: Fake, capsys: Any) -> None:
    fake.merged, fake.worktrees = [PR], LINKED
    fake.remove_error = "failed to delete 'D:/rg-48': Directory not empty"
    assert task.main(["finish"]) == 0
    assert "leftover ignored files" in capsys.readouterr().out
    assert ["git", "branch", "-D", BRANCH] in fake.cmds


def test_finish_stops_when_the_worktree_stays_registered(fake: Fake) -> None:
    fake.merged, fake.worktrees = [PR], LINKED
    fake.remove_error = "busy: file in use"
    assert task.main(["finish"]) == 1
    assert ["git", "branch", "-D", BRANCH] not in fake.cmds


def test_start_branches_from_main_and_commits_today_edit(fake: Fake) -> None:
    fake.status = " M docs/PROJECT_PLAN.md\n"
    assert task.main(["start", "SCRUM-48", "SCRUM-49", "--branch", BRANCH, "--comment", "p"]) == 0
    git = [c for c in fake.cmds if c[1] in ("switch", "pull", "add", "commit")]
    assert git[:3] == [["git", "switch", "main"], ["git", "pull", "--ff-only"],
                       ["git", "switch", "-c", BRANCH]]
    assert git[3] == ["git", "add", "docs/PROJECT_PLAN.md"]
    assert "SCRUM-48, SCRUM-49" in git[4][-1]
    assert fake.jira == [["start", "SCRUM-48", "SCRUM-49", "--comment", "p"]]


def test_start_refuses_other_dirty_files(fake: Fake, capsys: Any) -> None:
    fake.status = " M backend/app/main.py\n M docs/PROJECT_PLAN.md\n"
    assert task.main(["start", "SCRUM-48", "--branch", "feat/SCRUM-48-releases"]) == 1
    assert "backend/app/main.py" in capsys.readouterr().err
    assert fake.jira == [] and not any(c[1] == "switch" for c in fake.cmds)


@pytest.mark.parametrize("branch", ["feat/releases-ui", "feat/SCRUM-50-other", "SCRUM-48"])
def test_start_refuses_branch_without_first_key(fake: Fake, branch: str) -> None:
    assert task.main(["start", "SCRUM-48", "--branch", branch]) == 1
    assert fake.jira == []


def test_finish_refuses_unmerged_pr(fake: Fake, capsys: Any) -> None:
    assert task.main(["finish"]) == 1
    assert "no merged PR" in capsys.readouterr().err
    assert fake.jira == [] and not any(c[:2] == ["git", "switch"] for c in fake.cmds)


def test_finish_marks_every_key_done_cleans_up_and_checks_sprint(fake: Fake) -> None:
    fake.merged = [PR]
    assert task.main(["finish"]) == 0
    done, close = fake.jira
    assert done[:3] == ["done", "SCRUM-48", "SCRUM-49"]
    assert done[done.index("--pr") + 1] == PR["url"]
    assert "PR #30" in done[done.index("--comment") + 1]
    assert close == ["sprint-close"]
    assert ["git", "branch", "-D", BRANCH] in fake.cmds
    assert ["git", "pull", "--ff-only"] in fake.cmds


def test_finish_still_cleans_git_when_jira_fails(fake: Fake, capsys: Any) -> None:
    fake.merged, fake.jira_rc = [PR], 1
    assert task.main(["finish"]) == 1
    assert ["git", "branch", "-D", BRANCH] in fake.cmds
    assert [j[0] for j in fake.jira] == ["done"]  # no sprint-close after a failed done
    assert "Jira not updated" in capsys.readouterr().out


def test_finish_dry_run_changes_nothing(fake: Fake) -> None:
    fake.merged = [PR]
    assert task.main(["finish", "--dry-run"]) == 0
    assert not any(c[1] in ("switch", "pull") or c[:3] == ["git", "branch", "-D"] for c in fake.cmds)
    assert all("--dry-run" in j for j in fake.jira)


def test_finish_refuses_main(fake: Fake) -> None:
    assert task.main(["finish", "--branch", "main"]) == 1


# --- sprint releases ---

SPRINTS = (
    "| Sprint | Epic | Started | Closed | Tag |\n|---|---|---|---|---|\n"
    "| 0 Setup | SCRUM-5 | Mon | Tue | none |\n"
    "| 1 Foundation | SCRUM-12 | Thu | Sat | `v0.1.0` |\n"
    "| 2 Releases and tracking | SCRUM-13 | Sat | Tue | `v0.2.0` |\n"
    "| 3 Approval engine | SCRUM-14 | Tue | open | `v0.3.0` |\n"
    "| 4 DevOps | SCRUM-15 | not started | | `v1.0.0` |\n"
)


def _releases(fake: Fake, monkeypatch: pytest.MonkeyPatch, released: list[str],
              oid: str | None = "abc123") -> None:
    task.PLAN_FILE.write_text(SPRINTS, encoding="utf-8")
    base = fake.run

    def run(args: list[str]) -> str:
        if args[:3] == ["gh", "release", "list"]:
            return json.dumps([{"tagName": t} for t in released])
        if args[:3] == ["gh", "pr", "list"] and args[4].startswith("docs/sprint-"):
            return json.dumps([{"mergeCommit": {"oid": oid}}] if oid else [])
        return base(args)

    monkeypatch.setattr(task, "run", run)


def _created(fake: Fake) -> list[list[str]]:
    return [c for c in fake.cmds if c[:3] == ["gh", "release", "create"]]


def test_finish_releases_closed_sprints_that_have_none(fake: Fake,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    fake.merged = [PR]
    _releases(fake, monkeypatch, released=["v0.1.0"])
    assert task.main(["finish"]) == 0
    assert [c[3] for c in _created(fake)] == ["v0.2.0"]  # not 0.1.0 (done), 0.3.0 (open), 1.0.0


def test_release_targets_the_close_pr_merge_commit(fake: Fake,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _releases(fake, monkeypatch, released=["v0.1.0"])
    assert task.main(["release"]) == 0
    (create,) = _created(fake)
    assert create[3] == "v0.2.0"
    assert create[create.index("--target") + 1] == "abc123"
    assert create[create.index("--notes-start-tag") + 1] == "v0.1.0"


def test_release_reports_a_sprint_without_a_close_pr(fake: Fake, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: Any) -> None:
    _releases(fake, monkeypatch, released=[], oid=None)
    assert task.main(["release"]) == 1
    assert "no merged PR from docs/sprint-1-close" in capsys.readouterr().out
    assert _created(fake) == []


def test_release_dry_run_creates_nothing(fake: Fake, monkeypatch: pytest.MonkeyPatch,
                                         capsys: Any) -> None:
    _releases(fake, monkeypatch, released=[])
    assert task.main(["release", "--dry-run"]) == 0
    assert _created(fake) == []
    assert capsys.readouterr().out.count("would run: gh release create") == 2


# --- saved bulk plan (start --plan, status, finish cleanup) ---

GOOD_PLAN = (
    "# Plan\n\n| Task | Files | Tests | Docs | Model · effort |\n|---|---|---|---|---|\n"
    "| **SCRUM-48** a | `a/x.py`, `a/y.py`. Reuse: `a/z.py:10-40` f() | t | d | sonnet · high |\n"
    "| **SCRUM-49** b | `web/p.tsx`. Reuse: `web/q.ts:1-30` g() | t | d | sonnet · medium |\n"
)


def _plan_file(tmp_path: Path, text: str = GOOD_PLAN) -> str:
    src = tmp_path / "approved.md"
    src.write_text(text, encoding="utf-8")
    return str(src)


def _saved(fake: Fake) -> Path:
    return fake.git_dir / "rg-bulk" / (BRANCH.replace("/", "_") + ".md")


def _start(fake: Fake, plan: str, *extra: str) -> int:
    return task.main(["start", "SCRUM-48", "SCRUM-49", "--branch", BRANCH, "--plan", plan, *extra])


def test_start_saves_the_plan_read_only_with_header(fake: Fake, tmp_path: Path) -> None:
    assert _start(fake, _plan_file(tmp_path)) == 0
    saved = _saved(fake)
    text = saved.read_text(encoding="utf-8")
    assert f"branch: {BRANCH}" in text and "keys: SCRUM-48 SCRUM-49" in text
    assert text.endswith(GOOD_PLAN)
    assert not os.access(saved, os.W_OK)
    meta, intact = task.read_plan(saved)
    assert intact and meta["keys"] == "SCRUM-48 SCRUM-49"


def test_start_refuses_to_overwrite_a_saved_plan(fake: Fake, tmp_path: Path, capsys: Any) -> None:
    assert _start(fake, _plan_file(tmp_path)) == 0
    before = _saved(fake).read_text(encoding="utf-8")
    fake.cmds.clear()
    fake.jira.clear()
    assert _start(fake, _plan_file(tmp_path, "# Other plan\n")) == 1
    assert "already saved" in capsys.readouterr().err
    assert _saved(fake).read_text(encoding="utf-8") == before
    assert fake.jira == [] and not any(c[1] == "switch" for c in fake.cmds)


def test_start_refuses_missing_or_empty_plan(fake: Fake, tmp_path: Path) -> None:
    assert _start(fake, str(tmp_path / "missing.md")) == 1
    assert _start(fake, _plan_file(tmp_path, "  \n")) == 1
    assert fake.jira == [] and not _saved(fake).exists()


def test_start_dry_run_saves_nothing(fake: Fake, tmp_path: Path) -> None:
    assert _start(fake, _plan_file(tmp_path), "--dry-run") == 0
    assert not _saved(fake).exists()


def test_status_counts_only_bulk_task_trailers(fake: Fake, tmp_path: Path, capsys: Any) -> None:
    assert _start(fake, _plan_file(tmp_path)) == 0
    capsys.readouterr()
    fake.trailers = "\n\nSCRUM-48\n\n"  # multi-key Today/tick commits carry no trailer
    assert task.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "done: SCRUM-48 | next: SCRUM-49 | remaining: SCRUM-49" in out
    fake.trailers = "SCRUM-49\nSCRUM-48\n"
    assert task.main(["status"]) == 0
    assert "next: none" in capsys.readouterr().out


def test_status_without_plan_exits_1(fake: Fake, capsys: Any) -> None:
    assert task.main(["status"]) == 1
    assert "no saved bulk plan" in capsys.readouterr().out


def test_status_flags_an_edited_plan(fake: Fake, tmp_path: Path, capsys: Any) -> None:
    assert _start(fake, _plan_file(tmp_path)) == 0
    saved = _saved(fake)
    os.chmod(saved, 0o600)
    saved.write_text(saved.read_text(encoding="utf-8") + "sneaky scope\n", encoding="utf-8")
    capsys.readouterr()
    assert task.main(["status"]) == 2
    assert "sha256 mismatch" in capsys.readouterr().err


def test_finish_deletes_the_saved_plan(fake: Fake, tmp_path: Path) -> None:
    assert _start(fake, _plan_file(tmp_path)) == 0
    fake.merged = [PR]
    assert task.main(["finish", "--dry-run"]) == 0
    assert _saved(fake).exists()
    assert task.main(["finish"]) == 0
    assert not _saved(fake).exists()


# --- plan lint (builder token budget) ---

def _row(key: str, files: int = 2, reuse: bool = True, model: str = "sonnet · medium") -> str:
    names = ", ".join(f"`backend/app/m{i}.py`" for i in range(files))
    return f"| **{key}** x | {names}.{' Reuse: `a.py:1-9` f()' if reuse else ''} | t | d | {model} |\n"


@pytest.mark.parametrize(
    ("rows", "flags", "expected"),
    [
        (_row("SCRUM-48") + _row("SCRUM-49"), (), []),
        (_row("SCRUM-48", files=9) + _row("SCRUM-49"), (), ["SCRUM-48: 9 code files"]),
        (_row("SCRUM-48", files=9) + _row("SCRUM-49"), ("large",), []),
        (_row("SCRUM-48", reuse=False) + _row("SCRUM-49"), (), ["SCRUM-48: no `Reuse:`"]),
        (_row("SCRUM-48", model="opus · high") + _row("SCRUM-49"), (), ["SCRUM-48: opus"]),
        (_row("SCRUM-48", model="opus · high") + _row("SCRUM-49"), ("opus",), []),
        (_row("SCRUM-48"), (), ["SCRUM-49: no plan table row"]),
    ],
)
def test_lint_plan(rows: str, flags: tuple[str, ...], expected: list[str]) -> None:
    problems = task.lint_plan("| Task | Files |\n|---|---|\n" + rows, ["SCRUM-48", "SCRUM-49"],
                              allow_large="large" in flags, allow_opus="opus" in flags)
    assert len(problems) == len(expected)
    for got, want in zip(problems, expected):
        assert got.startswith(want)


def test_a_file_named_twice_counts_once() -> None:
    row = "| SCRUM-48 | " + " ".join(["`a/b.py`"] * 12) + " Reuse: `x.py:1-2` | t | d | sonnet |"
    assert task.lint_plan(row, ["SCRUM-48"]) == []


def test_start_refuses_an_over_budget_plan_before_any_git_step(fake: Fake, tmp_path: Path,
                                                              capsys: Any) -> None:
    plan = _plan_file(tmp_path, "| Task |\n|---|\n" + _row("SCRUM-48", files=10) + _row("SCRUM-49"))
    assert _start(fake, plan) == 1
    assert "over the builder budget" in capsys.readouterr().err
    assert not _saved(fake).exists()
    assert fake.jira == [] and not any(c[1] == "switch" for c in fake.cmds)
    assert _start(fake, plan, "--allow-large") == 0


def test_escaped_pipes_stay_inside_the_files_cell() -> None:
    files = " ".join(f"`m{i}.py`" for i in range(5))
    row = (f"| SCRUM-48 | {files} status: done\|pending\|failed {files.replace('m', 'n')} "
           "Reuse: `x.py:1-2` | t | d | sonnet |")
    assert task.lint_plan(row, ["SCRUM-48"])[0].startswith("SCRUM-48: 10 code files")
