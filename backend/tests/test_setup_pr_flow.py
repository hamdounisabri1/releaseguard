"""The setup pull request and the connection checklist end to end (SCRUM-123): the API request,
the real ``github.open_setup_pr`` and ``github.refresh_setup_pr`` handlers, and the real GitHub
client against ``respx``. Unit-level cases live in ``test_setup_pr.py``, ``test_setup_templates.py``
and ``test_connection_checklist.py``; this file covers the whole flow and its safety invariants.
"""

import json
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.permissions import Role
from app.models import (
    Application,
    Environment,
    HealthCheck,
    InstallationRepository,
    Integration,
    SetupPullRequest,
    Workspace,
)
from app.models.enums import DeploymentStatus
from app.schemas.jobs import JobKind
from app.worker.handlers.github_setup import open_setup_pr_spec, refresh_setup_pr_spec
from app.worker.runner import Worker, WorkerConfig
from app.worker.sweeps import refresh_setup_prs
from tests.conftest import SITE_ORIGIN, TEST_DATABASE_URL, sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_integration,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.github_fakes import make_client, token_route
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
PUBLIC_ORIGIN = "https://releaseguard.example.com"
SETUP_REF = "refs/heads/releaseguard/setup"
CONFIG = WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600)
WRITES = ("POST", "PUT", "PATCH", "DELETE")


@pytest.fixture(autouse=True)
def _renderable(db_app: FastAPI) -> None:
    db_app.state.settings = db_app.state.settings.model_copy(
        update={
            "site_origin": PUBLIC_ORIGIN,
            "github_oidc_audience": PUBLIC_ORIGIN,
            "github_app_slug": "releaseguard-dev",
        }
    )


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now


def _worker(db: Session) -> Worker:
    settings = Settings(
        _env_file=None,
        env="local",
        site_origin=PUBLIC_ORIGIN,
        database_url=TEST_DATABASE_URL,
        github_oidc_audience=PUBLIC_ORIGIN,
        github_app_slug="releaseguard-dev",
    )
    client = make_client()
    return Worker(
        session=lambda: nullcontext(db),
        jobs={
            JobKind.OPEN_SETUP_PR.value: open_setup_pr_spec(client, settings),
            JobKind.REFRESH_SETUP_PR.value: refresh_setup_pr_spec(client),
        },
        config=CONFIG,
        clock=Clock(),
    )


def _ready(db: Session) -> tuple[Workspace, Integration, Application]:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    application = make_application(db, workspace)
    application.repository_id = uuid.uuid4().int % 10**9 + 1
    make_standard_environments(db, application)
    db.flush()
    return workspace, integration, application


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> None:
    sign_in(client, db, make_workspace_user(db, workspace, role).id, workspace.id)


def _setup_url(application: Application) -> str:
    return f"/api/v1/applications/{application.id}/setup-pr"


async def _request(
    client: AsyncClient, db: Session, workspace: Workspace, application: Application
) -> httpx.Response:
    _as(client, db, workspace, Role.ADMIN)
    return await client.post(_setup_url(application), headers=ORIGIN)


async def _checklist(
    client: AsyncClient, db: Session, workspace: Workspace, application: Application
) -> dict[str, Any]:
    _as(client, db, workspace, Role.VIEWER)
    response = await client.get(f"/api/v1/applications/{application.id}/connection")
    assert response.status_code == 200, response.text
    body = response.json()
    health = {i["status"] for i in body["items"] if i["key"] == "health_url"}  # one per environment
    return (
        {i["key"]: i["status"] for i in body["items"]}
        | {"health_url": health.pop() if len(health) == 1 else "mixed"}
        | {"_complete": body["complete"]}
    )


def _github(
    gh: respx.MockRouter,
    integration: Integration,
    application: Application,
    *,
    existing_pull: int | None = None,
    default_branch: str = "main",
) -> dict[str, respx.Route]:
    """Every GitHub call of the setup job, as a fake repository whose setup branch may exist."""
    repo = f"/repos/octo/{application.repository_name}"
    token_route(gh, integration.installation_id)
    gh.get(f"/repositories/{application.repository_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": application.repository_id,
                "name": application.repository_name,
                "owner": {"login": "octo"},
                "default_branch": default_branch,
            },
        )
    )
    gh.get(f"{repo}/git/ref/heads/{default_branch}").mock(
        return_value=httpx.Response(200, json={"object": {"sha": "b"}})
    )
    gh.get(f"{repo}/git/commits/b").mock(
        return_value=httpx.Response(200, json={"tree": {"sha": "t"}})
    )
    gh.post(f"{repo}/git/trees").mock(return_value=httpx.Response(201, json={"sha": "t2"}))
    gh.post(f"{repo}/git/commits").mock(return_value=httpx.Response(201, json={"sha": "c2"}))
    branch_exists = existing_pull is not None
    gh.get(f"{repo}/git/ref/heads/releaseguard/setup").mock(
        return_value=httpx.Response(200 if branch_exists else 404, json={})
    )
    pulls = [{"number": existing_pull}] if existing_pull is not None else []
    return {
        "create_ref": gh.post(f"{repo}/git/refs").mock(return_value=httpx.Response(201, json={})),
        "update_ref": gh.patch(f"{repo}/git/refs/heads/releaseguard/setup").mock(
            return_value=httpx.Response(200, json={})
        ),
        "list_pulls": gh.get(f"{repo}/pulls").mock(return_value=httpx.Response(200, json=pulls)),
        "create_pull": gh.post(f"{repo}/pulls").mock(
            return_value=httpx.Response(201, json={"number": 7, "html_url": "https://gh/pull/7"})
        ),
        "update_pull": gh.patch(f"{repo}/pulls/{existing_pull}").mock(
            return_value=httpx.Response(200, json={"html_url": f"https://gh/pull/{existing_pull}"})
        ),
    }


def _row(db: Session, application: Application) -> SetupPullRequest:
    db.expire_all()
    row = db.scalar(
        select(SetupPullRequest).where(SetupPullRequest.application_id == application.id)
    )
    assert row is not None
    return row


# --- (a) the renderer refuses unsafe names --------------------------------------------------


@pytest.mark.parametrize(
    ("owner", "name", "field"),
    [
        ("octo", "bad name", "repository_name"),
        ("octo", "repo$(id)", "repository_name"),
        ("octo", "repo\nrun: evil", "repository_name"),
        ("-octo", "repo", "repository_owner"),
        ("octo cat", "repo", "repository_owner"),
        ("octo;id", "repo", "repository_owner"),
    ],
)
async def test_unsafe_repository_names_are_refused_before_anything_is_queued(
    db_client: AsyncClient, db: Session, owner: str, name: str, field: str
) -> None:
    workspace, integration, application = _ready(db)
    integration.account_login = owner  # the owner check passes, so the renderer is what refuses
    application.repository_owner = owner
    application.repository_name = name
    db.flush()
    before = table_counts(db)

    response = await _request(db_client, db, workspace, application)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "setup_not_renderable"
    assert error["details"]["field"] == field
    assert (name if field == "repository_name" else owner) not in response.text
    assert table_counts(db) == before
    assert db.scalar(select(SetupPullRequest)) is None


# --- (b) never writes to the default branch -------------------------------------------------


@pytest.mark.parametrize("existing_pull", [None, 4], ids=["first run", "retry"])
async def test_the_job_only_ever_writes_the_setup_branch_and_pull_request(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter, existing_pull: int | None
) -> None:
    workspace, integration, application = _ready(db)
    routes = _github(gh, integration, application, existing_pull=existing_pull)
    await _request(db_client, db, workspace, application)

    await _worker(db).run_once()

    writes = [c.request for c in gh.calls if c.request.method in WRITES]
    assert writes
    repo = f"/repos/octo/{application.repository_name}"
    for request in writes:
        path = request.url.path
        assert "/contents/" not in path, path  # never the Contents API
        if path == f"{repo}/git/refs":
            assert json.loads(request.content)["ref"] == SETUP_REF
        elif "/git/refs/" in path:
            assert request.method == "PATCH"
            assert path == f"{repo}/git/refs/heads/releaseguard/setup"
        else:
            assert path.startswith("/app/installations/") or path.startswith(repo), path
    assert routes["create_ref"].called == (existing_pull is None)
    assert routes["update_ref"].called == (existing_pull is not None)


async def test_a_default_branch_named_like_the_setup_branch_writes_nothing(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    workspace, integration, application = _ready(db)
    _github(gh, integration, application, default_branch="releaseguard/setup")
    await _request(db_client, db, workspace, application)

    await _worker(db).run_once()

    writes = [c.request.url.path for c in gh.calls if c.request.method in WRITES]
    assert all(path.endswith("/access_tokens") for path in writes)
    row = _row(db, application)
    assert row.status == "failed"


# --- (c) a retry reuses the open pull request -----------------------------------------------


async def test_a_retry_updates_the_open_pull_request_instead_of_opening_another(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    workspace, integration, application = _ready(db)
    first = _github(gh, integration, application)
    await _request(db_client, db, workspace, application)
    await _worker(db).run_once()
    row = _row(db, application)
    assert (row.status, row.pr_number) == ("opened", 7)
    assert first["create_pull"].call_count == 1

    gh.reset()
    second = _github(gh, integration, application, existing_pull=7)
    assert (await _request(db_client, db, workspace, application)).status_code == 202
    await _worker(db).run_once()

    assert second["create_pull"].call_count == 0
    assert second["update_pull"].call_count == 1
    row = _row(db, application)
    assert (row.status, row.pr_number, row.request_count) == ("opened", 7, 2)


# --- (d) a missing permission -> needs_permission -------------------------------------------


@pytest.mark.parametrize("status", [403, 422])
async def test_a_refused_token_is_needs_permission_with_the_link_and_no_write(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter, status: int
) -> None:
    workspace, integration, application = _ready(db)
    gh.post(f"/app/installations/{integration.installation_id}/access_tokens").mock(
        return_value=httpx.Response(status, json={"message": "Resource not accessible"})
    )
    await _request(db_client, db, workspace, application)

    await _worker(db).run_once()

    row = _row(db, application)
    assert row.status == "needs_permission"
    assert row.permission_url == (
        f"https://github.com/settings/installations/{integration.installation_id}"
    )
    assert [c.request.url.path for c in gh.calls] == [
        f"/app/installations/{integration.installation_id}/access_tokens"
    ]
    _as(db_client, db, workspace, Role.VIEWER)
    body = (await db_client.get(_setup_url(application))).json()
    assert body["status"] == "needs_permission"
    assert body["permission_url"] == row.permission_url
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "failed"


# --- (e) the checklist across the whole flow ------------------------------------------------


def _list_repository(
    db: Session, workspace: Workspace, integration: Integration, application: Application
) -> None:
    db.add(
        InstallationRepository(
            workspace_id=workspace.id,
            integration_id=integration.id,
            github_repository_id=application.repository_id,
            owner=application.repository_owner,
            name=application.repository_name,
            default_branch="main",
            private=True,
            archived=False,
            synced_at=datetime.now(UTC),
        )
    )
    db.flush()


async def _refresh(
    db: Session, application: Application, gh: respx.MockRouter, window: int = 0, **pull: Any
) -> None:
    gh.get(f"/repositories/{application.repository_id}/pulls/7").mock(
        return_value=httpx.Response(200, json=pull)
    )
    now = datetime.now(UTC) + timedelta(minutes=5 * window)  # one job per window
    refresh_setup_prs(db, now, interval=timedelta(minutes=5))
    db.commit()
    await _worker(db).run_once()


async def test_the_checklist_follows_the_flow_until_it_is_complete(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    workspace, integration, application = _ready(db)
    _list_repository(db, workspace, integration, application)
    _github(gh, integration, application)

    items = await _checklist(db_client, db, workspace, application)
    assert items == {
        "github_app": "done",
        "repository_listed": "done",
        "repository_id": "done",
        "setup_pull_request": "pending",
        "first_release": "pending",
        "first_deployment": "pending",
        "health_url": "pending",
        "_complete": False,
    }

    await _request(db_client, db, workspace, application)
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "pending"  # requested
    await _worker(db).run_once()
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "pending"  # opened, not merged

    await _refresh(db, application, gh, state="open", merged=False)
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "pending"

    await _refresh(db, application, gh, 1, state="closed", merged=True)
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "done"
    assert items["_complete"] is False

    release = make_release(db, application)
    items = await _checklist(db_client, db, workspace, application)
    assert (items["first_release"], items["first_deployment"]) == ("done", "pending")

    environment = db.scalar(select(Environment).where(Environment.application_id == application.id))
    assert environment is not None
    deployment = make_deployment(db, release, environment)
    deployment.status = DeploymentStatus.SUCCEEDED.value
    db.flush()
    items = await _checklist(db_client, db, workspace, application)
    assert items["first_deployment"] == "done"
    assert items["_complete"] is False  # the health URL is not tested yet

    for env in db.scalars(select(Environment).where(Environment.application_id == application.id)):
        env.health_url = "https://example.com/health"
        db.add(
            HealthCheck(
                workspace_id=env.workspace_id,
                environment_id=env.id,
                kind="test",
                outcome="pass",
            )
        )
    db.flush()
    items = await _checklist(db_client, db, workspace, application)
    assert items["health_url"] == "done"
    assert items["_complete"] is True


async def test_a_closed_pull_request_fails_the_item(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    workspace, integration, application = _ready(db)
    _github(gh, integration, application)
    await _request(db_client, db, workspace, application)
    await _worker(db).run_once()

    await _refresh(db, application, gh, state="closed", merged=False)

    assert _row(db, application).pr_state == "closed"
    items = await _checklist(db_client, db, workspace, application)
    assert items["setup_pull_request"] == "failed"
