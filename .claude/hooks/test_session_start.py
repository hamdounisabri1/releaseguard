"""Tests for session_start.py (run: uv run --no-project --with pytest pytest .claude/hooks)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location(
    "session_start", Path(__file__).with_name("session_start.py")
)
assert spec and spec.loader
hook = importlib.util.module_from_spec(spec)
sys.modules["session_start"] = hook
spec.loader.exec_module(hook)

STATUS = "bulk plan: .git/rg-bulk/x.md (branch feat/SCRUM-1-2-x, saved 2026-12-01)\n" \
         "done: SCRUM-1 | next: SCRUM-2 | remaining: SCRUM-2"


@pytest.fixture(autouse=True)
def _stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", type("S", (), {"read": lambda self: "{}"})())


def _status(monkeypatch: pytest.MonkeyPatch, rc: int, out: str) -> None:
    monkeypatch.setattr(hook, "status", lambda cwd: (rc, out))


def test_prints_status_and_resume_hint_when_a_plan_exists(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _status(monkeypatch, 0, STATUS)
    assert hook.main() == 0
    out = capsys.readouterr().out
    assert "next: SCRUM-2" in out and "/bulk" in out and "never edit" in out


def test_warns_instead_of_resuming_when_the_plan_was_edited(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _status(monkeypatch, 2, STATUS + "\nwarning: the saved plan was edited")
    assert hook.main() == 0
    out = capsys.readouterr().out
    assert "Do not build" in out and "resume" not in out


def test_silent_without_a_saved_plan(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    _status(monkeypatch, 1, "no saved bulk plan for main")
    assert hook.main() == 0
    assert capsys.readouterr().out == ""


def test_fails_open_when_task_py_cannot_run(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    def boom(cwd: str) -> tuple[int, str]:
        raise subprocess.TimeoutExpired("task.py", 20)

    monkeypatch.setattr(hook, "status", boom)
    assert hook.main() == 0
    assert capsys.readouterr().out == ""
