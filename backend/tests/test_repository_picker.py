"""The repository picker's API (SCRUM-115): list and refresh the installation's synced
repositories, the install callback's re-sync, and ``repository_id`` filled on create. The API
never calls GitHub (``tests/network_guard.py`` fails any outbound call).
"""

import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, AuditLog, Integration, Job, Workspace
from app.models.enums import ApplicationStatus, IntegrationStatus
from app.repositories import installation_repositories as store
from app.repositories.installation_repositories import RepositoryRecord
from app.schemas.jobs import JobKind
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_application, make_integration, make_workspace, make_workspace_user

ORIGIN = {"Origin": SITE_ORIGIN}
BASE = "/api/v1/integrations"
LIST = f"{BASE}/github/repositories"
REFRESH = f"{LIST}/refresh"
KIND = JobKind.SYNC_GITHUB_REPOSITORIES.value
REFRESH_ACTION = "integration.repositories_refresh_requested"


@pytest.fixture(autouse=True)
def _app_configured(db_app: FastAPI) -> None:
    db_app.state.settings = db_app.state.settings.model_copy(
        update={
            "github_app_slug": "releaseguard-dev",
            "github_app_client_id": "Iv23liTestClient",
            "github_app_client_secret": SecretStr("test-client-secret"),
        }
    )


def _as(
    client: AsyncClient, db: Session, role: Role, workspace: Workspace | None = None
) -> Workspace:
    workspace = workspace or make_workspace(db)
    sign_in(client, db, make_workspace_user(db, workspace, role).id, workspace.id)
    return workspace


def _sync(
    db: Session, workspace: Workspace, integration: Integration, *repos: RepositoryRecord
) -> None:
    store.replace(db, workspace.id, integration.id, repos, datetime.now(UTC))
    db.flush()


def _record(number: int, owner: str = "octo", **overrides: Any) -> RepositoryRecord:
    fields: dict[str, Any] = {
        "github_repository_id": number,
        "owner": owner,
        "name": f"repo-{number}",
        "default_branch": "main",
        "private": False,
        "archived": False,
    } | overrides
    return RepositoryRecord(**fields)


def _jobs(db: Session, workspace: Workspace) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.workspace_id == workspace.id, Job.kind == KIND)))


def _refresh_audits(db: Session, workspace: Workspace) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.workspace_id == workspace.id, AuditLog.action == REFRESH_ACTION)
        )
        or 0
    )


# --- List -----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_admin_and_developer_list_the_synced_repositories(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = _as(db_client, db, role)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(1, private=True), _record(2, archived=True))

    response = await db_client.get(LIST)

    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["page"], body["page_size"]) == (2, 1, 50)
    first, second = body["items"]
    assert first["github_repository_id"] == 1
    assert first["full_name"] == "octo/repo-1"
    assert (first["owner"], first["name"], first["default_branch"]) == ("octo", "repo-1", "main")
    assert (first["private"], first["archived"], first["application_id"]) == (True, False, None)
    assert first["synced_at"]
    assert (second["private"], second["archived"]) == (False, True)


async def test_the_list_pages(db_client: AsyncClient, db: Session) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, *(_record(n) for n in range(1, 6)))

    response = await db_client.get(LIST, params={"page": 2, "page_size": 2})

    body = response.json()
    assert body["total"] == 5
    assert [item["name"] for item in body["items"]] == ["repo-3", "repo-4"]
    assert (await db_client.get(LIST, params={"page_size": 101})).status_code == 422


async def test_a_bound_repository_shows_its_active_application(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(1), _record(2), _record(3))
    bound = make_application(db, workspace)
    bound.repository_id = 1
    archived = make_application(db, workspace)
    archived.repository_id = 2
    archived.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    items = {i["github_repository_id"]: i for i in (await db_client.get(LIST)).json()["items"]}

    assert items[1]["application_id"] == str(bound.id)
    assert items[2]["application_id"] is None  # archived: the repository is free again
    assert items[3]["application_id"] is None


async def test_another_workspaces_application_never_marks_a_repository(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(1))
    other = make_application(db, make_workspace(db))
    other.repository_id = 1
    db.flush()

    (item,) = (await db_client.get(LIST)).json()["items"]

    assert item["application_id"] is None


async def test_another_workspaces_repositories_are_never_listed(
    db_client: AsyncClient, db: Session
) -> None:
    other = make_workspace(db)
    _sync(db, other, make_integration(db, other), _record(9))
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(1))

    body = (await db_client.get(LIST)).json()

    assert [item["github_repository_id"] for item in body["items"]] == [1]
    assert body["total"] == 1


@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER])
async def test_reviewer_and_viewer_cannot_list_or_refresh(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = _as(db_client, db, role)
    make_integration(db, workspace)

    listing = await db_client.get(LIST)
    refresh = await db_client.post(REFRESH, headers=ORIGIN)

    assert (listing.status_code, refresh.status_code) == (403, 403)
    assert listing.json()["error"]["code"] == "forbidden"
    assert _jobs(db, workspace) == []


@pytest.mark.parametrize(
    "status",
    [None, IntegrationStatus.PENDING, IntegrationStatus.INVALID, IntegrationStatus.DISCONNECTED],
    ids=["none", "pending", "invalid", "disconnected"],
)
async def test_without_an_active_installation_list_and_refresh_are_409(
    db_client: AsyncClient, db: Session, status: IntegrationStatus | None
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    if status is not None:
        make_integration(db, workspace, status=status)

    listing = await db_client.get(LIST)
    refresh = await db_client.post(REFRESH, headers=ORIGIN)

    assert (listing.status_code, refresh.status_code) == (409, 409)
    assert listing.json()["error"]["code"] == "github_not_connected"
    assert refresh.json()["error"]["code"] == "github_not_connected"
    assert _jobs(db, workspace) == []
    assert _refresh_audits(db, workspace) == 0


async def test_another_workspaces_integration_is_not_usable(
    db_client: AsyncClient, db: Session
) -> None:
    other = make_workspace(db)
    make_integration(db, other)
    _as(db_client, db, Role.ADMIN)

    assert (await db_client.get(LIST)).status_code == 409
    assert (await db_client.post(REFRESH, headers=ORIGIN)).status_code == 409
    assert _jobs(db, other) == []


async def test_listing_needs_a_session(db_client: AsyncClient) -> None:
    assert (await db_client.get(LIST)).status_code == 401


# --- Refresh --------------------------------------------------------------------------------


async def test_refresh_queues_one_job_however_often_it_is_clicked(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.DEVELOPER)
    integration = make_integration(db, workspace)

    first = await db_client.post(REFRESH, headers=ORIGIN)
    second = await db_client.post(REFRESH, headers=ORIGIN)

    assert (first.status_code, second.status_code) == (202, 202)
    assert (first.json(), second.json()) == ({"queued": True}, {"queued": False})
    (job,) = _jobs(db, workspace)
    assert job.payload == {"integration_id": str(integration.id)}
    assert job.dedupe_key is not None
    assert job.dedupe_key.startswith(f"{KIND}:{integration.id}:refresh:")
    assert _refresh_audits(db, workspace) == 1


async def test_refresh_queues_another_job_once_the_first_has_started(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    make_integration(db, workspace)
    await db_client.post(REFRESH, headers=ORIGIN)
    (job,) = _jobs(db, workspace)
    job.status = "running"
    db.flush()

    again = await db_client.post(REFRESH, headers=ORIGIN)

    assert again.json() == {"queued": True}
    assert len(_jobs(db, workspace)) == 2


async def test_a_pending_activation_sync_also_covers_a_refresh(
    db_client: AsyncClient, db: Session
) -> None:
    from app.services import integration_service
    from app.services.integration_service import InstallationInfo

    workspace = _as(db_client, db, Role.ADMIN)
    pending = make_integration(db, workspace, status=IntegrationStatus.PENDING)
    integration_service.complete_verification(
        db, workspace.id, pending.id, InstallationInfo("octo", {"actions": "write"})
    )

    response = await db_client.post(REFRESH, headers=ORIGIN)

    assert response.json() == {"queued": False}
    assert len(_jobs(db, workspace)) == 1


async def test_refresh_without_the_origin_header_is_403_and_queues_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    make_integration(db, workspace)

    response = await db_client.post(REFRESH)

    assert response.status_code == 403
    assert _jobs(db, workspace) == []


# --- Install callback ------------------------------------------------------------------------


async def _callback_body(
    client: AsyncClient, installation_id: int, **extra: object
) -> dict[str, Any]:
    started = await client.post(f"{BASE}/github/install-state", headers=ORIGIN)
    state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
    return {"installation_id": installation_id, "code": "oauth-code-1", "state": state, **extra}


async def test_the_callback_for_an_active_installation_queues_a_sync(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    body = await _callback_body(db_client, integration.installation_id, setup_action="update")

    response = await db_client.post(f"{BASE}/github/callback", json=body, headers=ORIGIN)

    assert response.status_code == 200
    assert response.json()["id"] == str(integration.id)
    (job,) = _jobs(db, workspace)
    assert job.payload == {"integration_id": str(integration.id)}
    assert _refresh_audits(db, workspace) == 1
    db.refresh(integration)
    assert integration.oauth_code is None  # the code is not kept for an active link


async def test_the_callback_for_an_active_installation_queues_one_sync_at_most(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    for _ in range(2):
        body = await _callback_body(db_client, integration.installation_id)
        await db_client.post(f"{BASE}/github/callback", json=body, headers=ORIGIN)

    assert len(_jobs(db, workspace)) == 1


async def test_the_callback_for_a_pending_installation_queues_no_sync(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace, status=IntegrationStatus.PENDING)
    body = await _callback_body(db_client, integration.installation_id)

    response = await db_client.post(f"{BASE}/github/callback", json=body, headers=ORIGIN)

    assert response.status_code == 200
    assert _jobs(db, workspace) == []


async def test_a_callback_without_our_state_cannot_trigger_a_sync(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    body = {"installation_id": integration.installation_id, "code": "c", "state": "S" * 43}

    response = await db_client.post(f"{BASE}/github/callback", json=body, headers=ORIGIN)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_install_state"
    assert _jobs(db, workspace) == []


# --- Creating an application -----------------------------------------------------------------


def _app_body(owner: str, name: str, **extra: Any) -> dict[str, Any]:
    return {"name": "TaskFlow", "repository_owner": owner, "repository_name": name, **extra}


async def test_create_fills_the_repository_id_from_the_synced_list(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.DEVELOPER)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, "Octo", name="TaskFlow"))

    response = await db_client.post(
        "/api/v1/applications", json=_app_body("octo", "taskflow"), headers=ORIGIN
    )

    assert response.status_code == 201, response.text
    assert response.json()["repository_id"] == 77  # matched case-insensitively


async def test_create_keeps_a_repository_id_that_matches_the_list(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, name="taskflow"))

    response = await db_client.post(
        "/api/v1/applications",
        json=_app_body("octo", "TaskFlow", repository_id=77),
        headers=ORIGIN,
    )

    assert response.status_code == 201
    assert response.json()["repository_id"] == 77


async def test_create_refuses_a_repository_id_listed_under_another_name(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, name="taskflow"))
    before = db.scalar(select(func.count()).select_from(AuditLog))

    response = await db_client.post(
        "/api/v1/applications",
        json=_app_body("octo", "someone-elses-repo", repository_id=77),
        headers=ORIGIN,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "repository_mismatch"
    assert db.scalar(select(func.count()).select_from(Application)) == 0
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before


async def test_create_refuses_a_listed_name_with_another_repository_id(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, name="taskflow"))
    before = db.scalar(select(func.count()).select_from(AuditLog))

    response = await db_client.post(
        "/api/v1/applications",
        json=_app_body("octo", "TaskFlow", repository_id=999),  # 999 isn't in the list
        headers=ORIGIN,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "repository_mismatch"
    assert db.scalar(select(func.count()).select_from(Application)) == 0
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before


@pytest.mark.parametrize("with_integration", [False, True], ids=["no-integration", "not-listed"])
async def test_create_is_unchanged_when_the_list_does_not_know_the_repository(
    db_client: AsyncClient, db: Session, with_integration: bool
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    if with_integration:
        _sync(db, workspace, make_integration(db, workspace), _record(1))

    bare = await db_client.post(
        "/api/v1/applications", json=_app_body("octo", "unlisted"), headers=ORIGIN
    )
    explicit = await db_client.post(
        "/api/v1/applications",
        json=_app_body("octo", "unlisted-too", repository_id=555),
        headers=ORIGIN,
    )

    assert bare.status_code == 201 and bare.json()["repository_id"] is None
    assert explicit.status_code == 201 and explicit.json()["repository_id"] == 555


async def test_create_ignores_another_workspaces_list_and_a_pending_installation(
    db_client: AsyncClient, db: Session
) -> None:
    other = make_workspace(db)
    _sync(db, other, make_integration(db, other), _record(9, name="taskflow"))
    workspace = _as(db_client, db, Role.ADMIN)
    pending = make_integration(db, workspace, status=IntegrationStatus.PENDING)
    _sync(db, workspace, pending, _record(10, name="taskflow-pending"))

    first = await db_client.post(
        "/api/v1/applications", json=_app_body("octo", "taskflow"), headers=ORIGIN
    )
    second = await db_client.post(
        "/api/v1/applications", json=_app_body("octo", "taskflow-pending"), headers=ORIGIN
    )

    assert first.json()["repository_id"] is None
    assert second.json()["repository_id"] is None
    assert uuid.UUID(first.json()["id"])


# --- Updating an application -----------------------------------------------------------------


@pytest.mark.parametrize(
    "patch",
    [
        {"repository_id": 999},  # the listed name with an unlisted id
        {"repository_name": "elsewhere", "repository_id": 77},  # the listed id under a new name
    ],
    ids=["listed-name-other-id", "listed-id-other-name"],
)
async def test_update_refuses_a_binding_the_list_contradicts(
    db_client: AsyncClient, db: Session, patch: dict[str, Any]
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, name="taskflow"))
    application = make_application(db, workspace)
    application.repository_name = "taskflow"
    db.flush()
    before = db.scalar(select(func.count()).select_from(AuditLog))

    response = await db_client.patch(
        f"/api/v1/applications/{application.id}", json=patch, headers=ORIGIN
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "repository_mismatch"
    db.expire_all()
    row = db.get(Application, application.id)
    assert row is not None
    assert (row.repository_name, row.repository_id) == ("taskflow", None)
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before


async def test_update_to_the_listed_binding_still_works(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.DEVELOPER)
    integration = make_integration(db, workspace)
    _sync(db, workspace, integration, _record(77, name="taskflow"))
    application = make_application(db, workspace)

    response = await db_client.patch(
        f"/api/v1/applications/{application.id}",
        json={"repository_name": "TaskFlow", "repository_id": 77},
        headers=ORIGIN,
    )

    assert response.status_code == 200, response.text
    assert response.json()["repository_id"] == 77
