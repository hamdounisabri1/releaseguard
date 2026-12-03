"""Tests for builder_guard.py (run: uv run --no-project --with pytest pytest .claude/hooks)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location(
    "builder_guard", Path(__file__).with_name("builder_guard.py")
)
assert spec and spec.loader
guard = importlib.util.module_from_spec(spec)
sys.modules["builder_guard"] = guard
spec.loader.exec_module(guard)

COMMIT = """git add backend && git commit -m "$(cat <<'EOF'
feat(api): SCRUM-1 thing

cat big.py > out.py and tee notes.md are prose here.

Bulk-Task: SCRUM-1
EOF
)\""""


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "big.py").write_text("x = 1\n" * 900, encoding="utf-8")
    (tmp_path / "mid.py").write_text("x = 1\n" * 100, encoding="utf-8")
    (tmp_path / "small.py").write_text("x = 1\n" * 40, encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.py").write_text("x = 1\n" * 900, encoding="utf-8")
    rules = tmp_path / ".claude" / "rules"
    rules.mkdir(parents=True)
    (rules / "backend.md").write_text("rule\n" * 70, encoding="utf-8")
    return tmp_path


def payload(tool: str, tool_input: dict[str, Any], cwd: Path, agent: str | None = "task-builder"):
    p: dict[str, Any] = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd)}
    if agent is not None:
        p["agent_type"] = agent
    return p


def bash(command: str, cwd: Path, agent: str | None = "task-builder"):
    return guard.decide(payload("Bash", {"command": command}, cwd, agent))


def read(cwd: Path, file: str, agent: str | None = "task-builder", **extra: Any):
    return guard.decide(payload("Read", {"file_path": str(cwd / file), **extra}, cwd, agent))


# --- Read -----------------------------------------------------------------------------------

def test_whole_read_of_a_big_file_is_blocked(repo: Path) -> None:
    message = read(repo, "big.py")
    assert message and "900 lines" in message and "grep -n" in message


def test_ranged_read_of_a_big_file_passes(repo: Path) -> None:
    assert read(repo, "big.py", offset=100, limit=200) is None


def test_a_limit_over_the_range_cap_is_blocked(repo: Path) -> None:
    assert read(repo, "big.py", offset=1, limit=600)


def test_whole_read_of_a_small_file_or_a_rules_file_passes(repo: Path) -> None:
    assert read(repo, "mid.py") is None
    assert read(repo, ".claude/rules/backend.md") is None  # needed before an Edit


def test_a_missing_file_passes(repo: Path) -> None:
    assert read(repo, "nope.py") is None


# --- Bash reads -----------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "cat big.py",
        "cd sub && cat deep.py",  # resolved after the cd
        "cat mid.py small.py",  # 140 lines together
        "cat .claude/rules/backend.md",
        "cat *.py",
        "head -n 200 big.py",
        "tail -300 big.py",
        "sed -n 1,400p big.py",
        "sed -n '1,200p;300,400p' big.py",
        "sed -n 10,\\$p big.py",
    ],
)
def test_shell_reads_over_budget_are_blocked(repo: Path, command: str) -> None:
    assert bash(command, repo), command


@pytest.mark.parametrize(
    "command",
    [
        "cat small.py",
        "head -n 60 big.py",
        "sed -n 100,180p big.py",
        'grep -n "def \\|class " big.py',
        "wc -l big.py mid.py",
        "ls backend",
        "git diff --stat",
        "timeout 600 uv run pytest tests/test_x.py -q -x 2>&1 | tail -20",
        "pnpm test applications 2>&1 | tail -40",
        "py -3 .claude/scripts/task.py status",
        COMMIT,
    ],
)
def test_ordinary_builder_commands_pass(repo: Path, command: str) -> None:
    assert bash(command, repo) is None, command


# --- Bash writes ----------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "python - <<'EOF'\np='a.py'\ns=open(p).read()\nopen(p,'w').write(s)\nEOF",
        "python -c \"import pathlib; pathlib.Path('a.py').write_text('x')\"",
        "cat > new.py <<'EOF'\nx = 1\nEOF",
        "echo x >> notes.md",
        "printf 'x' | tee a.ts",
    ],
)
def test_shell_writes_are_blocked(repo: Path, command: str) -> None:
    message = bash(command, repo)
    assert message and "Edit or Write" in message, command


@pytest.mark.parametrize(
    "command",
    [
        "python - <<'EOF'\nimport json\nprint(json.load(open('x.json')))\nEOF",
        "uv run pytest -q > /dev/null 2>&1",
        "git log --oneline -3 > /dev/null",
    ],
)
def test_non_writing_shell_passes(repo: Path, command: str) -> None:
    assert bash(command, repo) is None, command


# --- Scope and failure ----------------------------------------------------------------------

@pytest.mark.parametrize("agent", [None, "release-safety-reviewer", "general-purpose"])
def test_other_agents_and_the_main_session_are_untouched(repo: Path, agent: str | None) -> None:
    assert bash("cat big.py", repo, agent) is None
    assert read(repo, "big.py", agent) is None


def test_main_blocks_with_exit_2(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload(
        "Bash", {"command": "cat big.py"}, repo))))
    with pytest.raises(SystemExit) as exc:
        guard.main()
    assert exc.value.code == 2
    assert "token budget" in capsys.readouterr().err


@pytest.mark.parametrize("stdin", ["not json", "[]", "{}"])
def test_bad_input_fails_open(monkeypatch: pytest.MonkeyPatch, stdin: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    guard.main()  # no SystemExit
