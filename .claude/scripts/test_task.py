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

    def run(self, args: list[str]) -> str:
        self.cmds.append(args)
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
    return f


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


# --- saved bulk plan (start --plan, status, finish cleanup) ---

def _plan_file(tmp_path: Path, text: str = "# Plan\n\n| Task | files |\n") -> str:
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
    assert text.endswith("# Plan\n\n| Task | files |\n")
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
