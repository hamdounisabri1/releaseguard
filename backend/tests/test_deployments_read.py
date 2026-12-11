"""``GET /deployments``, ``GET /deployments/{id}`` and ``GET /deployments/{id}/events``
(SCRUM-49): history with filters, details with context, the ordered timeline, and scoping.
"""

import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, Deployment, Environment, Release, Workspace
from app.models.enums import DeploymentErrorCode, DeploymentStatus, EnvironmentType, EventSource
from app.services import deployment_service
from app.services.audit import Actor
from tests.conftest import sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)

URL = "/api/v1/deployments"
E = EnvironmentType
S = DeploymentStatus


def _setup(
    db: Session, workspace: Workspace
) -> tuple[Application, dict[EnvironmentType, Environment], Release]:
    application = make_application(db, workspace)
    environments = make_standard_environments(db, application)
    return application, environments, make_release(db, application, version="1.2.0")


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user.id


def _older(deployment: Deployment, minutes: int, db: Session) -> None:
    deployment.created_at = deployment.created_at - timedelta(minutes=minutes)
    db.flush()


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_sees_the_history_newest_first_with_context(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, role)
    application, envs, release = _setup(db, workspace)
    first = make_deployment(db, release, envs[E.DEVELOPMENT], S.SUCCEEDED)
    _older(first, 5, db)
    second = make_deployment(db, release, envs[E.STAGING], S.DEPLOYING)

    response = await db_client.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["id"] for item in body["items"]] == [str(second.id), str(first.id)]
    assert body["total"] == 2
    item = body["items"][0]
    assert (
        item["application_id"],
        item["application_name"],
        item["environment_type"],
        item["release_version"],
        item["status"],
    ) == (str(application.id), application.name, "staging", "1.2.0", "deploying")


async def test_filters_narrow_the_history(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    application, envs, release = _setup(db, workspace)
    other_release = make_release(db, application, version="1.3.0")
    dev = make_deployment(db, release, envs[E.DEVELOPMENT], S.SUCCEEDED)
    staging = make_deployment(db, release, envs[E.STAGING], S.FAILED)
    newer = make_deployment(db, other_release, envs[E.DEVELOPMENT], S.QUEUED)
    other_app = make_application(db, workspace, name="Other")
    other_env = make_standard_environments(db, other_app)[E.DEVELOPMENT]
    make_deployment(db, make_release(db, other_app), other_env, S.SUCCEEDED)

    cases = {
        "application_id": (application.id, {dev.id, staging.id, newer.id}),
        "environment_id": (envs[E.DEVELOPMENT].id, {dev.id, newer.id}),
        "release_id": (release.id, {dev.id, staging.id}),
        "status": ("failed", {staging.id}),
    }
    for name, (value, expected) in cases.items():
        response = await db_client.get(URL, params={name: str(value)})
        assert response.status_code == 200, response.text
        ids = {uuid.UUID(item["id"]) for item in response.json()["items"]}
        assert ids == expected, name


async def test_rollback_of_filter_returns_the_rollback_only(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    application, envs, release = _setup(db, workspace)
    older = make_release(db, application, version="1.1.0")
    failed = make_deployment(db, release, envs[E.STAGING], S.UNHEALTHY)
    rollback = make_deployment(db, older, envs[E.STAGING], S.SUCCEEDED)
    rollback.operation_type = "rollback"
    rollback.rollback_of_deployment_id = failed.id
    other = make_deployment(db, older, envs[E.DEVELOPMENT], S.SUCCEEDED)
    db.flush()

    response = await db_client.get(URL, params={"rollback_of_deployment_id": str(failed.id)})

    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["items"]] == [str(rollback.id)]
    assert str(other.id) not in response.text
    # the original has nothing rolled back from it
    response = await db_client.get(URL, params={"rollback_of_deployment_id": str(rollback.id)})
    assert response.json()["total"] == 0


async def test_rollback_of_filter_on_a_foreign_deployment_matches_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    _setup(db, workspace)
    foreign = make_workspace(db)
    f_app, f_envs, f_release = _setup(db, foreign)
    f_failed = make_deployment(db, f_release, f_envs[E.STAGING], S.UNHEALTHY)
    f_older = make_release(db, f_app, version="1.1.0")
    f_rollback = make_deployment(db, f_older, f_envs[E.STAGING], S.SUCCEEDED)
    f_rollback.operation_type = "rollback"
    f_rollback.rollback_of_deployment_id = f_failed.id
    db.flush()

    response = await db_client.get(URL, params={"rollback_of_deployment_id": str(f_failed.id)})

    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


async def test_the_history_pages(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    _, envs, release = _setup(db, workspace)
    for minutes, env in enumerate((E.DEVELOPMENT, E.STAGING, E.PRODUCTION)):
        _older(make_deployment(db, release, envs[env], S.SUCCEEDED), minutes, db)

    response = await db_client.get(URL, params={"page": 2, "page_size": 2})

    body = response.json()
    assert (len(body["items"]), body["total"], body["page"]) == (1, 3, 2)
    assert body["items"][0]["environment_type"] == "production"


async def test_another_workspaces_deployments_never_appear(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.ADMIN)
    foreign_app, foreign_envs, foreign_release = _setup(db, make_workspace(db))
    make_deployment(db, foreign_release, foreign_envs[E.DEVELOPMENT], S.SUCCEEDED)

    for params in (
        {},
        {"application_id": str(foreign_app.id)},
        {"environment_id": str(foreign_envs[E.DEVELOPMENT].id)},
        {"release_id": str(foreign_release.id)},
    ):
        response = await db_client.get(URL, params=params)
        assert response.status_code == 200
        assert (response.json()["items"], response.json()["total"]) == ([], 0), params


async def test_a_foreign_id_beside_an_own_one_matches_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    application, envs, release = _setup(db, workspace)
    make_deployment(db, release, envs[E.DEVELOPMENT], S.SUCCEEDED)
    _, foreign_envs, _ = _setup(db, make_workspace(db))

    response = await db_client.get(
        URL,
        params={
            "application_id": str(application.id),
            "environment_id": str(foreign_envs[E.DEVELOPMENT].id),
        },
    )

    assert response.status_code == 200
    assert (response.json()["items"], response.json()["total"]) == ([], 0)


async def test_an_unknown_status_filter_is_422(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, make_workspace(db), Role.VIEWER)

    response = await db_client.get(URL, params={"status": "pending"})

    assert response.status_code == 422


async def test_one_deployment_shows_its_failure(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    _, envs, release = _setup(db, workspace)
    deployment = make_deployment(db, release, envs[E.STAGING], S.FAILED)
    deployment.error_code = DeploymentErrorCode.RUN_FAILED.value
    deployment.error_summary = "The deploy run finished with conclusion 'failure'."
    db.flush()

    response = await db_client.get(f"{URL}/{deployment.id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["error_code"], body["environment_type"]) == (
        "failed",
        "run_failed",
        "staging",
    )
    assert body["release_version"] == "1.2.0"


@pytest.mark.parametrize("path", ["", "/events"])
@pytest.mark.parametrize("foreign", [True, False], ids=["another-workspace", "unknown"])
async def test_a_deployment_outside_the_workspace_is_404(
    db_client: AsyncClient, db: Session, path: str, foreign: bool
) -> None:
    _as(db_client, db, make_workspace(db), Role.ADMIN)
    if foreign:
        _, envs, release = _setup(db, make_workspace(db))
        deployment_id = make_deployment(db, release, envs[E.DEVELOPMENT]).id
    else:
        deployment_id = uuid.uuid4()

    response = await db_client.get(f"{URL}/{deployment_id}{path}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_the_timeline_lists_each_state_in_order(db_client: AsyncClient, db: Session) -> None:
    """Every transition here runs in the test's one transaction, so all events share ``now()``:
    the order must still follow the state machine.
    """
    workspace = make_workspace(db)
    user_id = _as(db_client, db, workspace, Role.DEVELOPER)
    user = Actor.user(workspace.id, user_id)
    system = Actor.system(workspace.id)
    _, envs, release = _setup(db, workspace)
    deployment = deployment_service.create_deployment(
        db,
        release=release,
        environment=envs[E.DEVELOPMENT],
        status=S.QUEUED,
        actor=user,
        source=EventSource.USER,
    )
    deployment_service.transition(
        db, deployment, S.DEPLOYING, actor=system, source=EventSource.WORKER
    )
    deployment_service.transition(
        db,
        deployment,
        S.FAILED,
        actor=system,
        source=EventSource.WEBHOOK,
        details={"conclusion": "failure"},
        error_code=DeploymentErrorCode.RUN_FAILED,
        error_summary="The deploy run finished with conclusion 'failure'.",
    )

    response = await db_client.get(f"{URL}/{deployment.id}/events")

    assert response.status_code == 200, response.text
    events = response.json()
    assert [(e["from_status"], e["to_status"]) for e in events] == [
        (None, "queued"),
        ("queued", "deploying"),
        ("deploying", "failed"),
    ]
    assert [e["source"] for e in events] == ["user", "worker", "webhook"]
    assert events[0]["actor_id"] == str(user_id)
    assert events[0]["actor_name"]
    assert events[1]["actor_name"] is None
    assert events[2]["details"] == {"conclusion": "failure", "error_code": "run_failed"}
