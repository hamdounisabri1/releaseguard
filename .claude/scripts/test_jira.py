"""Tests for jira.py (run: uv run --no-project --with pytest pytest .claude/hooks .claude/scripts).

No network: urllib.request.urlopen is replaced by a fake that records every call.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location("jira_cli", Path(__file__).with_name("jira.py"))
assert spec and spec.loader
jira = importlib.util.module_from_spec(spec)
sys.modules["jira_cli"] = jira
spec.loader.exec_module(jira)

SECRET = "tok-SHOULD-NEVER-PRINT"
ENV = {"JIRA_URL": "https://example.invalid", "JIRA_EMAIL": "me@x.invalid", "JIRA_API_TOKEN": SECRET}

TRANSITIONS = {
    "transitions": [
        {"id": "11", "name": "To Do"},
        {"id": "21", "name": "In Progress"},
        {"id": "31", "name": "Done"},
    ]
}


class FakeResp(io.BytesIO):
    def __enter__(self) -> FakeResp:
        return self

    def __exit__(self, *a: object) -> None:
        self.close()


class FakeJira:
    """Routes (method, path) to canned responses; fails for keys in `fail`."""

    def __init__(self, fail: set[str] | None = None, today: list[str] | None = None) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.fail = fail or set()
        self.today = today or []
        self.sprints: list[dict[str, Any]] = []
        self.sprint_issues: list[dict[str, Any]] | None = None

    def __call__(self, req: Any, timeout: int = 0) -> FakeResp:
        method, path = req.get_method(), req.full_url.removeprefix(ENV["JIRA_URL"])
        body = json.loads(req.data) if req.data else None
        self.calls.append((method, path, body))
        if any(k in path for k in self.fail):
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)  # type: ignore[arg-type]
        if path.endswith("/transitions") and method == "GET":
            out: Any = TRANSITIONS
        elif "/board/" in path and path.split("?")[0].endswith("/sprint"):
            out = {"values": self.sprints}
        elif path.startswith("/rest/api/3/search/jql") and self.sprint_issues is not None:
            out = {"issues": self.sprint_issues}
        elif path.startswith("/rest/api/3/search/jql"):
            out = {"issues": [{"key": k, "fields": {"labels": ["today"]}} for k in self.today]}
        else:
            out = None
        return FakeResp(json.dumps(out).encode() if out is not None else b"")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeJira:
    f = FakeJira()
    monkeypatch.setattr(jira.urllib.request, "urlopen", f)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    return f


def test_keys_arg_dedupes_and_rejects_foreign_keys() -> None:
    assert jira.keys_arg(["scrum-27,SCRUM-28", "SCRUM-27"]) == ["SCRUM-27", "SCRUM-28"]
    with pytest.raises(jira.JiraError):
        jira.keys_arg(["OTHER-1"])


def test_plan_tasks_reads_order_tick_and_estimate() -> None:
    text = "- [x] SCRUM-18 *(2 h)* a\n- [ ] SCRUM-27 *(1 h)* b\n- [ ] SCRUM-29 *(30 min)* c\n"
    assert jira.plan_tasks(text) == [
        ("SCRUM-18", True, "2 h"),
        ("SCRUM-27", False, "1 h"),
        ("SCRUM-29", False, "30 min"),
    ]


def test_adf_text_drops_stale_estimate_line() -> None:
    doc = jira.adf_doc("Goal line\nEstimate: 0.5d\nLast line")
    assert jira.adf_text(doc) == "Goal line\nLast line"


def test_start_looks_up_transition_once_and_comments(fake: FakeJira, capsys: Any) -> None:
    rc = jira.main(["start", "SCRUM-27", "SCRUM-28", "--comment", "plan"])
    assert rc == 0
    gets = [c for c in fake.calls if c[0] == "GET"]
    assert len(gets) == 1  # transition ids cached across keys
    posts = [c for c in fake.calls if c[1].endswith("/transitions") and c[0] == "POST"]
    assert [p[2]["transition"]["id"] for p in posts] == ["21", "21"]
    assert sum(1 for c in fake.calls if c[1].endswith("/comment")) == 2
    assert "SCRUM-28 -> In Progress ok" in capsys.readouterr().out


def test_done_partial_failure_exits_non_zero_and_continues(
    fake: FakeJira, capsys: Any
) -> None:
    fake.fail = {"SCRUM-27"}
    rc = jira.main(["done", "SCRUM-27", "SCRUM-28", "--pr", "https://example.invalid/pr/1"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "SCRUM-27 -> FAILED: POST /rest/api/3/issue/SCRUM-27/comment -> HTTP 400" in out
    assert "SCRUM-28 -> Done ok" in out
    label_ops = [c[2] for c in fake.calls if c[0] == "PUT" and "SCRUM-28" in c[1]]
    assert label_ops == [{"update": {"labels": [{"remove": "today"}]}}]


def test_dry_run_writes_nothing(fake: FakeJira) -> None:
    assert jira.main(["done", "--dry-run", "SCRUM-27"]) == 0
    assert jira.main(["start", "--dry-run", "SCRUM-27"]) == 0
    assert fake.calls == []


def test_today_sets_exact_set(fake: FakeJira) -> None:
    fake.today = ["SCRUM-26", "SCRUM-27"]
    assert jira.main(["today", "SCRUM-27", "SCRUM-28"]) == 0
    puts = {c[1].rsplit("/", 1)[1]: c[2]["update"]["labels"][0] for c in fake.calls if c[0] == "PUT"}
    assert puts == {"SCRUM-28": {"add": "today"}, "SCRUM-26": {"remove": "today"}}


def test_missing_env_is_an_error_not_a_crash(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    assert jira.main(["brief", "SCRUM-27"]) == 1
    assert "missing env vars" in capsys.readouterr().err


def test_no_comment_file_option() -> None:
    # A file option would let the script post local files (e.g. .env) to Jira.
    with pytest.raises(SystemExit):
        jira.build_parser().parse_args(["start", "SCRUM-27", "--comment-file", ".env"])


def test_secrets_never_printed(fake: FakeJira, capsys: Any) -> None:
    fake.fail = {"SCRUM-27"}
    jira.main(["start", "SCRUM-27"])
    jira.main(["brief"])  # usage error path
    out = capsys.readouterr()
    for secret in (SECRET, ENV["JIRA_EMAIL"], ENV["JIRA_URL"]):
        assert secret not in out.out + out.err


PLAN_TEXT = """### Sprint 2
- [x] SCRUM-36 *(30 min)* done
- [ ] SCRUM-48 *(30 min)* releases list
- [ ] SCRUM-49 *(30 min)* deployments list

### Today
- **Date:** Mon 30 Nov 2026
- **Done today:** SCRUM-36

### Labels
- [ ] SCRUM-4 *(1 h)* never touched by SCRUM-48
"""


def test_tick_plan_ticks_and_lists_done_today() -> None:
    text, ticked, missing = jira.tick_plan(PLAN_TEXT, ["SCRUM-48", "SCRUM-49"])
    assert (ticked, missing) == (["SCRUM-48", "SCRUM-49"], [])
    assert "- [x] SCRUM-48 *(30 min)*" in text and "- [x] SCRUM-49 *(30 min)*" in text
    assert "- **Done today:** SCRUM-36 · SCRUM-48 · SCRUM-49" in text
    assert "- [ ] SCRUM-4 *(1 h)*" in text  # a prefix key is never ticked


def test_tick_plan_is_idempotent_and_reports_unknown_keys() -> None:
    once, _, _ = jira.tick_plan(PLAN_TEXT, ["SCRUM-48"])
    twice, ticked, missing = jira.tick_plan(once, ["SCRUM-48", "SCRUM-99"])
    assert twice == once
    assert (ticked, missing) == ([], ["SCRUM-99"])


def test_tick_plan_adds_done_today_line_when_absent() -> None:
    text = PLAN_TEXT.replace("- **Done today:** SCRUM-36\n", "")
    out, _, _ = jira.tick_plan(text, ["SCRUM-48"])
    today = out.split("### Today\n")[1].split("\n### ")[0]
    assert today.rstrip().endswith("- **Done today:** SCRUM-48")


def test_tick_needs_no_jira_env_and_dry_run_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    plan = tmp_path / "PROJECT_PLAN.md"
    plan.write_text(PLAN_TEXT, encoding="utf-8")
    monkeypatch.setattr(jira, "PLAN", plan)
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    assert jira.main(["tick", "--dry-run", "SCRUM-48"]) == 0
    assert plan.read_text(encoding="utf-8") == PLAN_TEXT
    assert jira.main(["tick", "SCRUM-48"]) == 0
    assert "- [x] SCRUM-48" in plan.read_text(encoding="utf-8")
    assert jira.main(["tick", "SCRUM-99"]) == 1
    assert "not in the plan checklist: SCRUM-99" in capsys.readouterr().out


def test_unauthenticated_error_hints_at_the_token(fake: FakeJira, capsys: Any) -> None:
    def not_found(req: Any, timeout: int = 0) -> FakeResp:
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)  # type: ignore[arg-type]

    jira.urllib.request.urlopen = not_found  # fixture's monkeypatch restores it
    jira.main(["done", "SCRUM-27"])
    assert "HTTP 404 (check JIRA_API_TOKEN)" in capsys.readouterr().out


def _issue(key: str, category: str) -> dict[str, Any]:
    status = {"statusCategory": {"key": category}}
    return {"key": key, "fields": {"status": status, "parent": {"key": "SCRUM-13"}}}


UNDATED = [
    {"id": 6, "state": "active", "name": "Sprint 2", "startDate": "2026-11-28T10:52:00.000Z"},
    {"id": 7, "state": "future", "name": "Sprint 3"},
    {"id": 8, "state": "future", "name": "Sprint 4"},
]


def test_board_sprints_keeps_board_order_for_undated_sprints(fake: FakeJira) -> None:
    # A dated sprint later on the board must not jump ahead of the undated next one.
    dated = {"id": 9, "state": "future", "name": "Sprint 5", "startDate": "2020-01-01T00:00:00.000Z"}
    fake.sprints = [*UNDATED, dated]
    active, nxt = jira.board_sprints(jira.Jira())
    assert active and active["id"] == 6
    assert nxt and nxt["id"] == 7


def test_sprint_close_starts_next_now_with_nominal_end_and_prints_dates(
    fake: FakeJira, capsys: Any
) -> None:
    fake.sprints = UNDATED
    fake.sprint_issues = [_issue("SCRUM-35", "done")]
    assert jira.main(["sprint-close"]) == 0
    out = capsys.readouterr().out
    assert "sprint 'Sprint 2' closed " in out and " UTC" in out
    assert "sprint 'Sprint 3' started " in out and "not a deadline" in out
    start = next(c[2] for c in fake.calls if c[1] == "/rest/agile/1.0/sprint/7")
    assert start["state"] == "active"
    begin = jira.datetime.strptime(start["startDate"], "%Y-%m-%dT%H:%M:%S.000Z")
    end = jira.datetime.strptime(start["endDate"], "%Y-%m-%dT%H:%M:%S.000Z")
    assert (end - begin).days == jira.NOMINAL_SPRINT_DAYS


def test_sprint_close_changes_nothing_while_a_task_is_open(fake: FakeJira, capsys: Any) -> None:
    fake.sprints = UNDATED
    fake.sprint_issues = [_issue("SCRUM-35", "done"), _issue("SCRUM-117", "new")]
    assert jira.main(["sprint-close"]) == 0
    assert "still open: SCRUM-117" in capsys.readouterr().out
    writes = [c for c in fake.calls if c[0] != "GET" and "/search/" not in c[1]]
    assert writes == []
