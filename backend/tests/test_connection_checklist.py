"""The connection checklist (SCRUM-120): ``GET /applications/{id}/connection`` (every item's
done, pending and failed state, scoping, roles), the setup pull request state refresh (sweep and
``github.refresh_setup_pr`` job) and that the GET never writes.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    Application,
    AuditLog,
    Environment,
    HealthCheck,
    InstallationRepository,
    Integration,
    Job,
    SetupPullRequest,
    Workspace,
)
from app.models.enums import (
    ApplicationStatus,
    DeploymentStatus,
    EnvironmentType,
    IntegrationStatus,
    PullRequestState,
)
from app.repositories import run_tracking
from app.schemas.jobs import JobKind
from app.services import setup_pr_service
from app.services.github_client import GitHubPermanentError
from app.worker.handlers.github_setup import refresh_setup_pr_spec
from app.worker.runner import Worker, WorkerConfig
from app.worker.sweeps import refresh_setup_prs
from tests.conftest import sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_integration,
    make_release,
    make_workspace,
    make_workspace_user,
)
from tests.github_fakes import make_client, token_route

KIND = JobKind.REFRESH_SETUP_PR.value
CONFIG = WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600)
INTERVAL = timedelta(minutes=5)


def _url(application: Application) -> str:
    return f"/api/v1/applications/{application.id}/connection"


def _workspace(db: Session, *, integration: bool = True) -> tuple[Workspace, Application]:
    workspace = make_workspace(db)
    if integration:
        make_integration(db, workspace)
    application = make_application(db, workspace)
    db.flush()
    return workspace, application


def _list_repository(
    db: Session,
    workspace: Workspace,
    application: Application,
    *,
    github_id: int | None = None,
    name: str | None = None,
) -> None:
    """List the application's repository; under its ``repository_id`` when it has one."""
    integration = db.scalar(select(Integration).where(Integration.workspace_id == workspace.id))
    assert integration is not None
    db.add(
        InstallationRepository(
            workspace_id=workspace.id,
            integration_id=integration.id,
            github_repository_id=github_id
            or application.repository_id
            or uuid.uuid4().int % 10**9 + 1,
            owner=application.repository_owner.upper(),  # matched case-insensitively
            name=name or application.repository_name,
            default_branch="main",
            private=True,
            archived=False,
            synced_at=datetime.now(UTC),
        )
    )
    db.flush()


def _setup_row(
    db: Session, application: Application, status: str, **fields: Any
) -> SetupPullRequest:
    user = make_workspace_user(db, db.get(Workspace, application.workspace_id), Role.ADMIN)  # type: ignore[arg-type]
    row = SetupPullRequest(
        workspace_id=application.workspace_id,
        application_id=application.id,
        status=status,
        deploy_method="ssh_compose",
        requested_by=user.id,
        **fields,
    )
    db.add(row)
    db.flush()
    return row


async def _checklist(
    client: AsyncClient,
    db: Session,
    workspace: Workspace,
    application: Application,
    role: Role = Role.VIEWER,
) -> dict[str, Any]:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    response = await client.get(_url(application))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["application_id"] == str(application.id)
    return {item["key"]: item for item in body["items"]} | {"_complete": body["complete"]}


# --- the order and shape --------------------------------------------------------------------


async def test_a_fresh_application_lists_six_items_in_order_all_pending(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db, integration=False)
    user = make_workspace_user(db, workspace, Role.VIEWER)
    sign_in(db_client, db, user.id, workspace.id)

    response = await db_client.get(_url(application))

    body = response.json()
    assert [item["key"] for item in body["items"]] == [
        "github_app",
        "repository_listed",
        "repository_id",
        "setup_pull_request",
        "first_release",
        "first_deployment",
    ]  # no environment yet, so no health item
    assert {item["status"] for item in body["items"]} == {"pending"}
    assert body["complete"] is False
    assert all(item["fix_hint"] for item in body["items"])  # each pending item says what to do


# --- 1. github_app --------------------------------------------------------------------------


async def test_github_app_is_pending_without_an_integration(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db, integration=False)
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "pending"
    assert "installed" in items["github_app"]["detail"]


async def test_github_app_is_pending_while_the_installation_is_unverified(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db, integration=False)
    make_integration(db, workspace, status=IntegrationStatus.PENDING)
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "pending"
    assert items["repository_listed"]["status"] == "pending"


async def test_github_app_is_done_when_active(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "done"
    assert items["github_app"]["fix_hint"] is None


@pytest.mark.parametrize("status", [IntegrationStatus.DISCONNECTED, IntegrationStatus.INVALID])
async def test_a_removed_integration_shows_the_app_as_failed(
    db_client: AsyncClient, db: Session, status: IntegrationStatus
) -> None:
    workspace, application = _workspace(db, integration=False)
    make_integration(db, workspace, status=status)
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "failed"
    assert items["github_app"]["fix_hint"]
    assert items["repository_listed"]["status"] == "pending"  # waits for the App


async def test_a_new_active_integration_wins_over_an_old_disconnected_one(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db, integration=False)
    make_integration(db, workspace, status=IntegrationStatus.DISCONNECTED)
    make_integration(db, workspace)
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "done"


# --- 2. repository_listed -------------------------------------------------------------------


async def test_repository_listed_is_done_when_the_synced_list_has_it(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    _list_repository(db, workspace, application)
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_listed"]["status"] == "done"


async def test_repository_listed_fails_when_connected_but_not_listed(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_listed"]["status"] == "failed"
    assert "access" in items["repository_listed"]["fix_hint"]


async def test_a_bound_repository_is_found_by_id_after_a_rename(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    application.repository_id = 777
    _list_repository(db, workspace, application, name="renamed-on-github")
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_listed"]["status"] == "done"


async def test_a_bound_repository_is_not_found_by_name_under_another_id(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    application.repository_id = 777
    _list_repository(db, workspace, application, github_id=778)  # same name, another repository
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_listed"]["status"] == "failed"


# --- 3. repository_id -----------------------------------------------------------------------


async def test_repository_id_is_pending_then_done(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_id"]["status"] == "pending"

    application.repository_id = 4242
    db.flush()
    items = await _checklist(db_client, db, workspace, application)
    assert items["repository_id"]["status"] == "done"


# --- 4. setup_pull_request ------------------------------------------------------------------


async def test_no_setup_request_is_pending(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"]["status"] == "pending"


@pytest.mark.parametrize(
    ("status", "fields", "expected", "needle"),
    [
        ("requested", {}, "pending", "opening"),
        ("opened", {"pr_number": 7, "pr_state": "open"}, "pending", "#7"),
        ("opened", {"pr_number": 7}, "pending", "#7"),
        ("opened", {"pr_number": 7, "pr_state": "merged"}, "done", "#7"),
        ("opened", {"pr_number": 7, "pr_state": "closed"}, "failed", "closed"),
        (
            "needs_permission",
            {"permission_url": "https://github.com/settings/installations/5"},
            "failed",
            "installations/5",
        ),
        ("failed", {"error_code": "branch_refused"}, "failed", "releaseguard/setup"),
        ("failed", {"error_code": "github_error"}, "failed", "again"),
    ],
)
async def test_setup_pull_request_states(
    db_client: AsyncClient,
    db: Session,
    status: str,
    fields: dict[str, Any],
    expected: str,
    needle: str,
) -> None:
    workspace, application = _workspace(db)
    _setup_row(db, application, status, **fields)

    item = (await _checklist(db_client, db, workspace, application))["setup_pull_request"]

    assert item["status"] == expected
    assert needle in (item["detail"] + " " + (item["fix_hint"] or "")).lower() or needle in (
        item["fix_hint"] or ""
    )
    assert (item["fix_hint"] is None) == (expected == "done")


async def test_a_closed_pull_request_says_to_request_a_new_one(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    _setup_row(db, application, "opened", pr_number=7, pr_state="closed")

    item = (await _checklist(db_client, db, workspace, application))["setup_pull_request"]

    assert item["status"] == "failed"
    assert "closed without merging" in item["detail"]
    assert "Request the setup pull request again" in item["fix_hint"]
    assert "reopened" in item["fix_hint"]


@pytest.mark.parametrize(
    "row",
    [
        None,
        ("requested", {}),
        ("opened", {"pr_number": 7, "pr_state": "open"}),
        ("opened", {"pr_number": 7, "pr_state": "closed"}),
        ("failed", {"error_code": "github_error"}),
    ],
)
async def test_a_repository_set_up_by_hand_completes_once_a_deployment_succeeded(
    db_client: AsyncClient, db: Session, row: tuple[str, dict[str, Any]] | None
) -> None:
    workspace, application = _workspace(db)
    if row is not None:
        _setup_row(db, application, row[0], **row[1])
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"]["status"] != "done"

    deployment = make_deployment(
        db, make_release(db, application), make_environment(db, application)
    )
    deployment.status = DeploymentStatus.SUCCEEDED.value
    db.flush()
    item = (await _checklist(db_client, db, workspace, application))["setup_pull_request"]

    assert item["status"] == "done"
    assert item["fix_hint"] is None
    assert "deploy.yml" in item["detail"]


# --- 5. first_release -----------------------------------------------------------------------


async def test_first_release(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application)
    assert items["first_release"]["status"] == "pending"

    make_release(db, application)
    items = await _checklist(db_client, db, workspace, application)
    assert items["first_release"]["status"] == "done"


# --- 6. first_deployment --------------------------------------------------------------------


async def test_first_deployment_is_pending_until_one_succeeds(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)
    release = make_release(db, application)
    make_deployment(db, release, environment, DeploymentStatus.QUEUED)

    items = await _checklist(db_client, db, workspace, application)
    assert items["first_deployment"]["status"] == "pending"

    deployment = make_deployment(
        db,
        make_release(db, application),
        make_environment(db, application, EnvironmentType.STAGING),
    )
    deployment.status = DeploymentStatus.SUCCEEDED.value
    db.flush()
    items = await _checklist(db_client, db, workspace, application)
    assert items["first_deployment"]["status"] == "done"


@pytest.mark.parametrize(
    ("error_code", "anchor", "needle"),
    [
        ("dispatch_failed", "#3-deployyml", "deploy.yml"),
        ("run_not_found", "#3-deployyml", "deploy.yml"),
        ("run_failed", "#manual-steps-releaseguard-never-does", "secrets"),
        ("run_cancelled", "#3-deployyml", "deployment"),
    ],
)
async def test_a_failed_deployment_points_to_the_guide_step_that_fixes_it(
    db_client: AsyncClient, db: Session, error_code: str, anchor: str, needle: str
) -> None:
    workspace, application = _workspace(db)
    deployment = make_deployment(
        db, make_release(db, application), make_environment(db, application)
    )
    deployment.status = DeploymentStatus.FAILED.value
    deployment.error_code = error_code
    db.flush()

    item = (await _checklist(db_client, db, workspace, application))["first_deployment"]

    assert item["status"] == "failed"
    assert item["guide_url"] == f"docs/CONNECT_YOUR_REPOSITORY.md{anchor}"
    assert needle in item["fix_hint"]
    assert error_code in item["detail"]


async def test_a_later_success_replaces_an_earlier_failure(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    failed = make_deployment(db, make_release(db, application), make_environment(db, application))
    failed.status = DeploymentStatus.FAILED.value
    failed.error_code = "run_failed"
    ok = make_deployment(
        db,
        make_release(db, application),
        make_environment(db, application, EnvironmentType.STAGING),
    )
    ok.status = DeploymentStatus.SUCCEEDED.value
    db.flush()

    items = await _checklist(db_client, db, workspace, application)

    assert items["first_deployment"]["status"] == "done"


async def test_a_newer_queued_deployment_after_a_failure_is_pending_again(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)
    failed = make_deployment(db, make_release(db, application), environment)
    failed.status = DeploymentStatus.FAILED.value
    failed.error_code = "run_failed"
    failed.created_at = datetime.now(UTC) - timedelta(hours=1)
    make_deployment(db, make_release(db, application), environment, DeploymentStatus.QUEUED)
    db.flush()

    items = await _checklist(db_client, db, workspace, application)

    assert items["first_deployment"]["status"] == "pending"


# --- the whole checklist --------------------------------------------------------------------


async def test_complete_when_every_item_is_done(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    application.repository_id = 99
    _list_repository(db, workspace, application)
    _setup_row(db, application, "opened", pr_number=3, pr_state="merged")
    environment = make_environment(db, application)
    deployment = make_deployment(db, make_release(db, application), environment)
    deployment.status = DeploymentStatus.SUCCEEDED.value
    environment.health_url = "https://example.com/health"
    _test_check(db, environment, "pass", http_status=200, response_time_ms=12)

    items = await _checklist(db_client, db, workspace, application)

    assert items["_complete"] is True
    assert {k: v["status"] for k, v in items.items() if k != "_complete"} == {
        key: "done"
        for key in (
            "github_app",
            "repository_listed",
            "repository_id",
            "setup_pull_request",
            "first_release",
            "first_deployment",
            "health_url",
        )
    }


# --- 7. health_url (SCRUM-139) --------------------------------------------------------------


def _test_check(
    db: Session,
    environment: Environment,
    outcome: str,
    *,
    http_status: int | None = None,
    response_time_ms: int | None = None,
    error: str | None = None,
    kind: str = "test",
) -> None:
    db.add(
        HealthCheck(
            workspace_id=environment.workspace_id,
            environment_id=environment.id,
            kind=kind,
            outcome=outcome,
            http_status=http_status,
            response_time_ms=response_time_ms,
            error_message=error,
        )
    )
    db.flush()


async def _health_items(
    db_client: AsyncClient, db: Session, workspace: Workspace, application: Application
) -> list[dict[str, Any]]:
    user = make_workspace_user(db, workspace, Role.VIEWER)
    sign_in(db_client, db, user.id, workspace.id)
    response = await db_client.get(_url(application))
    return [i for i in response.json()["items"] if i["key"] == "health_url"]


async def test_health_item_is_pending_without_a_url(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)

    (item,) = await _health_items(db_client, db, workspace, application)

    assert item["status"] == "pending"
    assert item["environment_id"] == str(environment.id)
    assert item["fix_hint"]


async def test_health_item_is_pending_until_tested_and_ignores_other_kinds(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)
    environment.health_url = "https://user:pw@example.com/health?token=x"
    _test_check(db, environment, "pass", http_status=200, response_time_ms=5, kind="scheduled")

    (item,) = await _health_items(db_client, db, workspace, application)

    assert item["status"] == "pending"
    assert "Test it" in item["fix_hint"]
    assert "pw" not in item["detail"]
    assert "token" not in item["detail"]


@pytest.mark.parametrize(
    ("outcome", "error"), [("fail", "timeout"), ("blocked", "address_not_allowed")]
)
async def test_health_item_fails_with_the_reason_after_a_bad_test(
    db_client: AsyncClient, db: Session, outcome: str, error: str
) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)
    environment.health_url = "https://example.com/health"
    _test_check(db, environment, outcome, error=error)

    (item,) = await _health_items(db_client, db, workspace, application)

    assert item["status"] == "failed"
    assert error in item["detail"]
    assert "Fix the URL" in item["fix_hint"]


async def test_health_item_is_done_after_a_passing_test(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db)
    environment = make_environment(db, application)
    environment.health_url = "https://example.com/health"
    _test_check(db, environment, "pass", http_status=200, response_time_ms=42)

    (item,) = await _health_items(db_client, db, workspace, application)

    assert item["status"] == "done"
    assert "200" in item["detail"]
    assert item["fix_hint"] is None


async def test_the_get_writes_nothing(db_client: AsyncClient, db: Session) -> None:
    workspace, application = _workspace(db)
    _setup_row(db, application, "opened", pr_number=3, pr_state="open")
    before = (
        db.scalar(select(func.count()).select_from(Job)),
        db.scalar(select(func.count()).select_from(AuditLog)),
    )

    await _checklist(db_client, db, workspace, application)

    assert (
        db.scalar(select(func.count()).select_from(Job)),
        db.scalar(select(func.count()).select_from(AuditLog)),
    ) == before


# --- permissions and scoping ----------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_can_read_the_checklist(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace, application = _workspace(db)
    items = await _checklist(db_client, db, workspace, application, role)
    assert items["github_app"]["status"] == "done"


async def test_another_workspaces_application_is_a_404(db_client: AsyncClient, db: Session) -> None:
    _, application = _workspace(db)
    other, _ = _workspace(db)
    user = make_workspace_user(db, other, Role.ADMIN)
    sign_in(db_client, db, user.id, other.id)

    response = await db_client.get(_url(application))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_an_unknown_application_is_a_404(db_client: AsyncClient, db: Session) -> None:
    workspace, _ = _workspace(db)
    user = make_workspace_user(db, workspace, Role.VIEWER)
    sign_in(db_client, db, user.id, workspace.id)

    response = await db_client.get(f"/api/v1/applications/{uuid.uuid4()}/connection")

    assert response.status_code == 404


async def test_another_workspaces_installation_does_not_count(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, application = _workspace(db, integration=False)
    _workspace(db)  # another workspace with an active installation
    items = await _checklist(db_client, db, workspace, application)
    assert items["github_app"]["status"] == "pending"


async def test_it_needs_a_session(db_client: AsyncClient, db: Session) -> None:
    _, application = _workspace(db)
    response = await db_client.get(_url(application))
    assert response.status_code == 401


# --- the refresh sweep and job --------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now


def _opened(
    db: Session, *, pr_state: str | None = "open"
) -> tuple[Workspace, Application, Integration, SetupPullRequest]:
    workspace, application = _workspace(db)
    application.repository_id = 5150
    integration = db.scalar(select(Integration).where(Integration.workspace_id == workspace.id))
    assert integration is not None
    row = _setup_row(db, application, "opened", pr_number=12, pr_state=pr_state)
    db.commit()
    return workspace, application, integration, row


def _refresh_jobs(db: Session, row: SetupPullRequest) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == KIND, Job.payload["setup_pull_request_id"].astext == str(row.id)
            )
        )
    )


def _worker(db: Session) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={KIND: refresh_setup_pr_spec(make_client())},
        config=CONFIG,
        clock=Clock(),
    )


def _fresh(db: Session, row: SetupPullRequest) -> SetupPullRequest:
    db.expire_all()
    fresh = db.get(SetupPullRequest, row.id)
    assert fresh is not None
    return fresh


def _pull_route(
    gh: respx.MockRouter, application: Application, integration: Integration, **body: Any
) -> respx.Route:
    token_route(gh, integration.installation_id)
    return gh.get(f"/repositories/{application.repository_id}/pulls/12").mock(
        return_value=httpx.Response(200, json=body)
    )


def test_the_sweep_enqueues_one_job_per_window_for_an_open_pull_request(db: Session) -> None:
    _, _, _, row = _opened(db)
    now = datetime.now(UTC)

    assert refresh_setup_prs(db, now, interval=INTERVAL) >= 1
    refresh_setup_prs(db, now + timedelta(seconds=1), interval=INTERVAL)

    [job] = _refresh_jobs(db, row)
    assert job.workspace_id == row.workspace_id
    assert job.payload == {"setup_pull_request_id": str(row.id), "pr_number": 12}
    refresh_setup_prs(db, now + INTERVAL, interval=INTERVAL)  # the next window
    assert len(_refresh_jobs(db, row)) == 2


@pytest.mark.parametrize("pr_state", ["merged", "closed", None])
def test_the_sweep_skips_a_pull_request_that_is_not_open(db: Session, pr_state: str | None) -> None:
    _, _, _, row = _opened(db, pr_state=pr_state)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    assert _refresh_jobs(db, row) == []


@pytest.mark.parametrize("status", ["requested", "failed", "needs_permission"])
def test_the_sweep_skips_a_row_that_is_not_opened(db: Session, status: str) -> None:
    _, _, _, row = _opened(db)
    row.status = status
    db.commit()
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    assert _refresh_jobs(db, row) == []


def test_the_sweep_skips_a_workspace_without_an_active_installation(db: Session) -> None:
    _, _, integration, row = _opened(db)
    integration.status = IntegrationStatus.DISCONNECTED.value
    db.commit()
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    assert _refresh_jobs(db, row) == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"state": "open", "merged": False}, "open"),
        ({"state": "closed", "merged": False}, "closed"),
        ({"state": "closed", "merged": True}, "merged"),
    ],
)
async def test_the_job_stores_the_pull_requests_state(
    db: Session, gh: respx.MockRouter, answer: dict[str, Any], expected: str
) -> None:
    _, application, integration, row = _opened(db)
    route = _pull_route(gh, application, integration, **answer)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()

    assert await _worker(db).run_once() == 1

    fresh = _fresh(db, row)
    assert (fresh.pr_state, fresh.pr_number, fresh.status) == (expected, 12, "opened")
    assert fresh.pr_checked_at is not None
    assert route.call_count == 1
    changed = list(
        db.scalars(
            select(AuditLog).where(
                AuditLog.target_id == application.id,
                AuditLog.action == "application.setup_pr_state_changed",
            )
        )
    )
    assert len(changed) == (0 if expected == "open" else 1)


async def test_a_merged_pull_request_completes_the_checklist_item(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    workspace, application, integration, row = _opened(db)
    _pull_route(gh, application, integration, state="closed", merged=True)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()
    await _worker(db).run_once()

    items = await _checklist(db_client, db, workspace, application)

    assert items["setup_pull_request"]["status"] == "done"
    assert _fresh(db, row).pr_state == "merged"


@pytest.mark.parametrize("status", [403, 404])
async def test_a_refusal_leaves_the_state_unchanged(
    db: Session, gh: respx.MockRouter, status: int
) -> None:
    _, application, integration, row = _opened(db)
    token_route(gh, integration.installation_id)
    gh.get(f"/repositories/{application.repository_id}/pulls/12").mock(
        return_value=httpx.Response(status, json={"message": "nope"})
    )
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()

    assert await _worker(db).run_once() == 1

    fresh = _fresh(db, row)
    assert fresh.pr_state == "open"
    assert fresh.pr_checked_at is not None  # stamped: it falls behind the others in the sweep
    [job] = _refresh_jobs(db, row)
    assert job.status == "done"  # not retried: the answer won't change


async def test_a_refused_row_does_not_starve_the_next_pull_request(
    db: Session, gh: respx.MockRouter
) -> None:
    _, first_app, first_integration, first = _opened(db)
    _, second_app, second_integration, second = _opened(db)
    token_route(gh, first_integration.installation_id)
    token_route(gh, second_integration.installation_id)
    refused = gh.get(f"/repositories/{first_app.repository_id}/pulls/12").mock(
        return_value=httpx.Response(404, json={"message": "Not Found"})
    )
    second_app.repository_id = 5151  # another repository: the second route is its own
    db.commit()
    answered = gh.get("/repositories/5151/pulls/12").mock(
        return_value=httpx.Response(200, json={"state": "closed", "merged": True})
    )
    # the sweep lists one row at a time here, so a stuck row would hide the other for good
    seen = []
    for _ in range(2):
        [row] = run_tracking.list_open_setup_pull_requests(db, limit=1)
        seen.append(row.id)
        setup_pr_service.mark_checked(db, row.workspace_id, row.id, 12, datetime.now(UTC))
        db.flush()
    assert set(seen) == {first.id, second.id}

    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()
    await _worker(db).run_once()
    await _worker(db).run_once()

    assert refused.call_count == 1
    assert answered.call_count == 1
    assert _fresh(db, second).pr_state == "merged"
    assert _fresh(db, first).pr_state == "open"


def test_the_sweep_skips_an_archived_application_and_one_without_a_repository_id(
    db: Session,
) -> None:
    _, application, _, row = _opened(db)
    assert len(_refresh_jobs(db, row)) == 0

    application.status = ApplicationStatus.ARCHIVED.value
    db.commit()
    assert row not in run_tracking.list_open_setup_pull_requests(db)

    application.status = ApplicationStatus.ACTIVE.value
    application.repository_id = None
    db.commit()
    assert row not in run_tracking.list_open_setup_pull_requests(db)

    application.repository_id = 5150
    db.commit()
    assert row in run_tracking.list_open_setup_pull_requests(db)


def test_mark_checked_stamps_only_the_open_pull_request_it_names(db: Session) -> None:
    _, _, _, row = _opened(db)
    now = datetime.now(UTC)

    assert setup_pr_service.mark_checked(db, row.workspace_id, row.id, 13, now) is False
    assert _fresh(db, row).pr_checked_at is None

    assert setup_pr_service.mark_checked(db, row.workspace_id, row.id, 12, now) is True
    stamped = _fresh(db, row)
    assert stamped.pr_checked_at == now
    assert stamped.pr_state == "open"

    row.pr_state = "merged"
    assert setup_pr_service.mark_checked(db, row.workspace_id, row.id, 12, now) is False


@pytest.mark.parametrize("late", [PullRequestState.OPEN, PullRequestState.CLOSED])
def test_a_merged_pull_request_never_goes_back(db: Session, late: PullRequestState) -> None:
    _, _, integration, row = _opened(db, pr_state="merged")
    audits = db.scalar(select(func.count()).select_from(AuditLog))

    recorded = setup_pr_service.record_pr_state(
        db,
        row.workspace_id,
        row.id,
        pr_number=12,
        installation_id=integration.installation_id,
        state=late,
        now=datetime.now(UTC),
    )

    assert recorded is False
    assert row.pr_state == "merged"
    assert row.pr_checked_at is None
    assert db.scalar(select(func.count()).select_from(AuditLog)) == audits


async def test_a_job_for_a_disconnected_installation_asks_github_nothing(
    db: Session, gh: respx.MockRouter
) -> None:
    _, application, integration, row = _opened(db)
    route = _pull_route(gh, application, integration, state="closed", merged=True)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    integration.status = IntegrationStatus.DISCONNECTED.value
    db.commit()

    await _worker(db).run_once()

    assert route.call_count == 0
    fresh = _fresh(db, row)
    assert fresh.pr_state == "open"
    assert fresh.pr_checked_at is not None  # a skipped row is stamped too


async def test_a_job_for_a_replaced_pull_request_writes_nothing(
    db: Session, gh: respx.MockRouter
) -> None:
    _, application, integration, row = _opened(db)
    _pull_route(gh, application, integration, state="closed", merged=True)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    row.pr_number = 13  # a new request opened another pull request meanwhile
    db.commit()

    await _worker(db).run_once()

    assert _fresh(db, row).pr_state == "open"


async def test_the_state_is_not_written_if_the_installation_changed_during_the_call(
    db: Session, gh: respx.MockRouter
) -> None:
    from app.worker.handlers import github_setup

    _, _, integration, row = _opened(db)
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()

    class Disconnecting:
        async def get_pull_request_state(self, *args: Any, **kwargs: Any) -> Any:
            integration.status = IntegrationStatus.DISCONNECTED.value
            db.commit()
            return PullRequestState.MERGED

    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={KIND: github_setup.refresh_setup_pr_spec(Disconnecting())},
        config=CONFIG,
        clock=Clock(),
    )
    await worker.run_once()

    assert _fresh(db, row).pr_state == "open"


async def test_a_transient_error_is_retried_by_the_runner(
    db: Session, gh: respx.MockRouter
) -> None:
    _, application, integration, row = _opened(db)
    token_route(gh, integration.installation_id)
    gh.get(f"/repositories/{application.repository_id}/pulls/12").mock(
        return_value=httpx.Response(503)
    )
    refresh_setup_prs(db, datetime.now(UTC), interval=INTERVAL)
    db.commit()

    await _worker(db).run_once()

    [job] = _refresh_jobs(db, row)
    assert job.status == "pending"
    assert job.attempts == 1
    assert _fresh(db, row).pr_state == "open"


def test_the_permanent_error_class_carries_the_status() -> None:
    assert GitHubPermanentError(404).status == 404
