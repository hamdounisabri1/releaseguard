"""Tests for check.py (run: uv run --no-project --with pytest pytest .claude/scripts).

No git, uv, pnpm or database: the commands and probes are replaced by fakes.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location("check_cli", Path(__file__).with_name("check.py"))
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
sys.modules["check_cli"] = check
spec.loader.exec_module(check)

WORKFLOW = Path(__file__).resolve().parents[1] / "rules" / "git-workflow.md"


# --- tier ---

@pytest.mark.parametrize(
    ("files", "tier"),
    [
        (["docs/PROJECT_PLAN.md", ".claude/commands/bulk.md", ".claude/scripts/task.py"], 0),
        (["frontend/app/page.tsx", "backend/tests/test_x.py"], 1),
        (["infra/docker-compose.yml"], 1),
        (["backend/app/services/application_service.py"], 2),
        (["backend/migrations/versions/0009_repos.py"], 3),
        (["backend/app/repositories/integrations.py"], 3),
        (["backend/app/services/github_client.py"], 3),
        (["backend/app/core/oidc.py"], 3),
        (["backend/app/worker/handlers/github_repositories.py"], 3),
        ([".github/workflows/ci.yml"], 3),
        (["backend/app/services/health/ssrf_guard.py"], 3),
    ],
)
def test_tier_of_paths(files: list[str], tier: int) -> None:
    assert check.classify(files, {}).tier == tier


def test_unknown_paths_count_as_tier_1_and_are_listed() -> None:
    res = check.classify([".pre-commit-config.yaml", "docs/x.md"], {})
    assert res.tier == 1 and res.unknown == [".pre-commit-config.yaml"]


def test_security_review_for_security_files() -> None:
    res = check.classify(["backend/app/core/webhooks.py", "frontend/app/page.tsx"], {})
    assert res.security == ["backend/app/core/webhooks.py"]


def test_security_review_for_token_lines_only() -> None:
    path = "backend/app/services/github_client.py"
    calls_only = check.classify([path], {path: ["    return await self._get('/repos')"]})
    assert calls_only.security == []
    token = check.classify([path], {path: ["    token = await self._installation_token(id)"]})
    assert token.security and "security lines changed" in token.security[0]
    unknown = check.classify([path], None)  # --files: lines can't be checked
    assert unknown.security == [f"{path} (lines not checked)"]


def test_tier_table_matches_git_workflow() -> None:
    row = next(ln for ln in WORKFLOW.read_text(encoding="utf-8").splitlines() if ln.startswith("| 3 |"))
    paths_cell = row.split("|")[2]
    assert re.findall(r"`([^`]+)`", paths_cell) == check.TIER3_TABLE


# --- gate ---

@pytest.mark.parametrize(
    ("files", "areas"),
    [
        (["docs/a.md", "backend/README.md"], []),
        (["backend/app/models/x.py"], ["backend", "migrations"]),
        (["backend/app/api/v1/apps.py"], ["backend", "api-types"]),
        (["frontend/app/page.tsx"], ["frontend"]),
        ([".claude/scripts/check.py", ".claude/commands/bulk.md"], ["tooling"]),
        (["infra/reverse-proxy/Caddyfile"], ["tooling"]),
        (["infra/docker-compose.monitoring.yml"], ["tooling"]),
        (["infra/monitoring/releaseguard-dashboard.json"], ["tooling"]),
    ],
)
def test_areas_for_changed_files(files: list[str], areas: list[str]) -> None:
    assert check.areas_for(files) == areas


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    ran: list[list[str]] = []

    def fake(cmd: list[str], cwd: Path) -> tuple[int, str]:
        ran.append(cmd)
        return (1, "E   assert 1 == 2\n1 failed") if cmd[-1] == "-q" and "pytest" in cmd else (0, "")

    monkeypatch.setattr(check, "run_cmd", fake)
    monkeypatch.setattr(check, "db_reachable", lambda: None)
    return ran


def test_gate_fails_when_a_check_fails(commands: list[list[str]], capsys: Any) -> None:
    assert check.main(["gate", "--only", "backend"]) == 1
    out = capsys.readouterr().out
    assert "ok   backend: ruff check" in out and "FAIL backend: pytest" in out
    assert "1 failed" in out and "3/4 checks passed" in out


def test_gate_passes_and_runs_the_migration_round_trip(commands: list[list[str]], capsys: Any) -> None:
    assert check.main(["gate", "--only", "migrations"]) == 0
    assert [c[-2:] for c in commands] == [
        ["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"], ["alembic", "check"],
    ]


def test_gate_never_runs_tooling_tests_beside_frontend(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression (3 Dec 2026): the post_edit tests' frontend/app/(hooktest-…) folder vanished
    # under a parallel ESLint scan and failed the gate with ENOENT.
    import threading
    import time

    active: set[str] = set()
    overlaps: list[str] = []
    lock = threading.Lock()

    def fake(cmd: list[str], cwd: Path) -> tuple[int, str]:
        kind = "tooling" if "pytest" in cmd and "--no-project" in cmd else (
            "frontend" if cwd.name == "frontend" else "other")
        with lock:
            if {kind, *active} >= {"tooling", "frontend"}:
                overlaps.append(" ".join(cmd))
            active.add(kind)
        time.sleep(0.02)
        with lock:
            active.discard(kind)
        return 0, ""

    monkeypatch.setattr(check, "run_cmd", fake)
    monkeypatch.setattr(check, "db_reachable", lambda: None)
    assert check.main(["gate", "--only", "frontend,tooling,backend"]) == 0
    assert overlaps == []


def test_gate_without_database_fails_fast(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(check, "run_cmd", lambda cmd, cwd: (0, ""))
    monkeypatch.setattr(check, "db_reachable", lambda: "Postgres not reachable at 127.0.0.1:5432")
    assert check.main(["gate", "--only", "backend"]) == 1
    assert "Postgres not reachable" in capsys.readouterr().out


def test_gate_docs_only_runs_nothing(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr(check, "changed_files", lambda base, untracked=False: ["docs/a.md"])
    assert check.main(["gate"]) == 0
    assert "no checks" in capsys.readouterr().out


@pytest.mark.parametrize("base", ["--output=/tmp/x", "-p", "main..HEAD", "a b", ""])
def test_base_must_be_a_branch_name(base: str) -> None:
    with pytest.raises(SystemExit):
        check.main(["tier", "--base", base])


def test_base_accepts_branch_names() -> None:
    assert check.ref_arg("origin/main") == "origin/main"


def test_gate_refuses_unknown_area(capsys: Any) -> None:
    assert check.main(["gate", "--only", "backend,deploy"]) == 1
    assert "unknown area deploy" in capsys.readouterr().err


def test_missing_tool_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check.shutil, "which", lambda name: None)
    rc, out = check.run_cmd(["uv", "run", "ruff"], Path("."))
    assert rc != 0 and "not found" in out


# --- dod ---

def _items(files: list[str], keys: list[str] | None = None, ticked: bool = True,
           dirty: list[str] | None = None, branch: str = "feat/SCRUM-114-x") -> dict[str, tuple[str, str]]:
    plan = [("SCRUM-114", ticked, "1 h")]
    tier = check.classify(files, {})
    items = check.dod_items(files, keys or ["SCRUM-114"], plan, dirty or [], tier, branch)
    return {item: (mark, evidence) for mark, item, evidence in items}


def test_dod_flags_a_missing_tick() -> None:
    mark, evidence = _items(["backend/app/x.py"], ticked=False)["Plan checkbox ticked in this PR"]
    assert mark == " " and "SCRUM-114" in evidence


def test_dod_flags_code_without_tests_and_models_without_migration() -> None:
    items = _items(["backend/app/models/repos.py"])
    assert items["Tests cover the happy path and failure paths"][0] == " "
    assert items["Alembic migration reversible and tested on a fresh database"][0] == " "


def test_dod_docs_only_marks_code_items_not_applicable() -> None:
    items = _items([".claude/commands/bulk.md"])
    for item in ("Tests cover the happy path and failure paths",
                 "Backend permission check + workspace scoping",
                 "UI has empty, loading, error and permission-denied states"):
        assert items[item][0] == "-"


def test_dod_flags_tooling_without_ai_tooling_doc_and_dirty_tree() -> None:
    items = _items([".claude/scripts/check.py"], dirty=["backend/app/main.py"])
    assert "AI_TOOLING" in items["Docs in sync"][1]
    assert items["Nothing left behind"][0] == " "
