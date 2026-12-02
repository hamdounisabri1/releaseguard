"""Tests for collect.py: plan parsing and progress from real sprint dates (no git or network)."""

import datetime as dt
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("collect", Path(__file__).with_name("collect.py"))
assert _spec and _spec.loader
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)

PLAN = """\
# Plan

## 2. Scope
### In v1
- Approvals
- Rollback

## 3. Sprint dates
| Sprint | Epic | Started | Closed | Tag |
|---|---|---|---|---|
| 1 Foundation | SCRUM-12 | Thu 26 Nov 2026 | Sat 28 Nov 2026 | `v0.1.0` |
| 2 Releases | SCRUM-13 | Sat 28 Nov 2026 | open | `v0.2.0` |
| 3 Approvals | SCRUM-14 | not started | | `v0.3.0` |

### Plan history
> notes

## 4. Sprint breakdown
### Sprint 1: Foundation (Thu 26 – Sat 28 Nov 2026) → `v0.1.0` · Epic SCRUM-12 ✓
- [x] SCRUM-1 *(2 h)* Models
- [x] SCRUM-2 *(30 min)* Seed
- [x] SCRUM-3 *(1.5 h)* Login page
  - [ ] sub-item without a key is ignored
### Sprint 2: Releases (started Sat 28 Nov 2026) → `v0.2.0` · Epic SCRUM-13
- [x] SCRUM-4 *(3 h)* Worker
- [ ] SCRUM-5 *(1 h)* Webhooks
### Sprint 3: Approvals (not started) → `v0.3.0` · Epic SCRUM-14
- [ ] SCRUM-6 *(2 h)* Gate

## 5. Work tracking
### Today
- **Date:** Wed 2 Dec 2026

## 6. Risks and non-negotiables
### Top delivery risks
| Risk | Early signal | Response |
|---|---|---|
| Webhooks slow | No release registered | Use reconcile |
### Non-negotiables
Approvals,
audit.

## 7. MVP acceptance checklist
- [x] **Setup:** done thing
- [ ] **Rollback:** open thing
"""


def test_sprints_count_tasks_and_hours_ignoring_keyless_subitems():
    s1, s2, _ = collect.parse_sprints(PLAN)
    assert (s1["number"], s1["epic"], s1["tag"], s1["title"]) == (1, "SCRUM-12", "v0.1.0", "Foundation")
    assert (s1["tasks_done"], s1["tasks_total"], s1["hours_total"]) == (3, 3, 4.0)
    assert s1["all_done"] is True
    assert [t["key"] for t in s2["open_tasks"]] == ["SCRUM-5"]


def test_sprint_dates_read_real_start_and_close_only():
    assert collect.parse_sprint_dates(PLAN) == {
        1: {"started": "2026-11-26", "closed": "2026-11-28"},
        2: {"started": "2026-11-28", "closed": None},
        3: {"started": None, "closed": None},
    }
    assert collect.parse_date("Mon 23 Nov 2026") == "2026-11-23"
    assert collect.parse_date("not started") is None


def test_progress_has_no_deadline_and_uses_real_dates():
    p = collect.progress(PLAN, dt.date(2026, 12, 2))
    assert p["deadline"] is None
    assert "spi" not in p and "buffer_hours" not in p
    assert p["project_started"] == "2026-11-26" and p["days_since_start"] == 7
    assert (p["tasks_done"], p["tasks_total"]) == (4, 6)
    assert (p["hours_done"], p["hours_total"], p["hours_remaining"]) == (7.0, 10.0, 3.0)
    assert p["percent_done_by_size"] == 70.0
    assert p["current_sprint"] == 2
    s1, s2, s3 = p["sprints"]
    assert (s1["state"], s1["days_running"], s1["hours_per_day"]) == ("closed", 3, 1.33)
    assert (s2["state"], s2["days_running"], s2["hours_per_day"]) == ("active", 5, 0.6)
    assert (s3["state"], s3["days_running"], s3["hours_per_day"]) == ("waiting", None, None)
    assert p["closed_sprints_hours_per_day"] == 1.33


def test_progress_before_any_sprint_started():
    plan = PLAN.replace("Thu 26 Nov 2026 | Sat 28 Nov 2026", "not started | ").replace(
        "| Sat 28 Nov 2026 | open", "| not started | ")
    p = collect.progress(plan, dt.date(2026, 11, 20))
    assert p["project_started"] is None and p["current_sprint"] is None
    assert p["closed_sprints_hours_per_day"] is None


def test_plan_facts_risks_non_negotiables_and_mvp():
    f = collect.plan_facts(PLAN, dt.date(2026, 12, 2))
    assert "milestones" not in f and "cut_list" not in f
    assert f["risks"] == [{"risk": "Webhooks slow", "signal": "No release registered", "response": "Use reconcile"}]
    assert f["non_negotiables"] == "Approvals, audit."
    assert f["mvp_acceptance"] == [{"done": True, "item": "Setup: done thing"},
                                   {"done": False, "item": "Rollback: open thing"}]
    assert f["in_scope_v1"] == ["Approvals", "Rollback"]
    assert f["today_block"] == ["**Date:** Wed 2 Dec 2026"]


def test_yaml_job_names():
    src = "on: push\njobs:\n  backend:\n    runs-on: x\n\n  frontend:\n    steps: []\n"
    assert collect.section_yaml_keys(src, "jobs") == ["backend", "frontend"]
