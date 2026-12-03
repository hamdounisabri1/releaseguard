"""The setup pull request (SCRUM-119, ADR-0008): ``POST/GET /applications/{id}/setup-pr`` (the
API checks and enqueues, never calls GitHub) and the ``github.open_setup_pr`` worker job (opened,
needs_permission, branch refused, retried then failed, stale attempts write nothing).
"""

import json
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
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
from app.models import Application, AuditLog, Integration, Job, SetupPullRequest, Workspace
from app.models.enums import ApplicationStatus, IntegrationStatus, JobStatus
from app.schemas.jobs import JobKind
from app.services.github_client import (
    GitHubNeedsPermissionError,
    GitHubPermanentError,
    GitHubRepositoryNotInInstallationError,
    GitHubTransientError,
    OpenedPullRequest,
    SetupBranchRefusedError,
    SetupFile,
)
from app.services.setup_templates import DEPLOY_WORKFLOW_PATH, SetupParams, render_setup
from app.worker.handlers.github_setup import open_setup_pr_spec
from app.worker.runner import Worker, WorkerConfig
from tests.conftest import SITE_ORIGIN, TEST_DATABASE_URL, sign_in
from tests.factories import (
    make_application,
    make_integration,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.github_fakes import make_client, token_route

ORIGIN = {"Origin": SITE_ORIGIN}
KIND = JobKind.OPEN_SETUP_PR.value
PUBLIC_ORIGIN = "https://releaseguard.example.com"
AUDIENCE = "https://releaseguard.example.com"
SLUG = "releaseguard-dev"
CONFIG = WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": "local",
        "site_origin": PUBLIC_ORIGIN,
        "database_url": TEST_DATABASE_URL,
        "github_oidc_audience": AUDIENCE,
        "github_app_slug": SLUG,
    } | overrides
    return Settings(_env_file=None, **values)


@pytest.fixture(autouse=True)
def _renderable(db_app: FastAPI) -> None:
    # The CSRF middleware keeps the test origin; the service reads these settings.
    db_app.state.settings = db_app.state.settings.model_copy(
        update={
            "site_origin": PUBLIC_ORIGIN,
            "github_oidc_audience": AUDIENCE,
            "github_app_slug": SLUG,
        }
    )


@dataclass
class Ready:
    workspace: Workspace
    integration: Integration
    application: Application


def _ready(db: Session, workspace: Workspace | None = None) -> Ready:
    workspace = workspace or make_workspace(db)
    integration = make_integration(db, workspace)
    application = make_application(db, workspace)
    application.repository_id = uuid.uuid4().int % 10**9 + 1
    make_standard_environments(db, application)
    db.flush()
    return Ready(workspace, integration, application)


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user.id


def _url(application: Application) -> str:
    return f"/api/v1/applications/{application.id}/setup-pr"


def _jobs(db: Session, workspace: Workspace) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(Job.workspace_id == workspace.id, Job.kind == KIND).order_by(Job.id)
        ).all()
    )


def _audit(
    db: Session, application: Application, prefix: str = "application.setup_pr"
) -> list[str]:
    """The setup actions recorded, sorted (one test transaction shares ``now()``)."""
    return sorted(
        db.scalars(
            select(AuditLog.action).where(
                AuditLog.target_id == application.id, AuditLog.action.startswith(prefix)
            )
        ).all()
    )


def _row(db: Session, application: Application) -> SetupPullRequest | None:
    db.expire_all()
    return db.scalar(
        select(SetupPullRequest).where(SetupPullRequest.application_id == application.id)
    )


# --- POST /applications/{id}/setup-pr -------------------------------------------------------


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_admin_and_developer_request_it_and_one_job_is_queued(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter, role: Role
) -> None:
    ready = _ready(db)
    user_id = _as(db_client, db, ready.workspace, role)

    response = await db_client.post(_url(ready.application), json={}, headers=ORIGIN)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "requested"
    assert body["deploy_method"] == "ssh_compose"
    assert body["head_branch"] == "releaseguard/setup"
    assert body["request_count"] == 1
    assert body["requested_by"] == str(user_id)
    (job,) = _jobs(db, ready.workspace)
    assert job.payload == {"setup_pull_request_id": body["id"], "request_count": 1}
    assert job.dedupe_key == f"{KIND}:{body['id']}:1"
    assert _audit(db, ready.application) == ["application.setup_pr_requested"]
    assert gh.calls.call_count == 0  # the API never calls GitHub


async def test_a_second_request_while_requested_queues_no_second_job(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)

    first = await db_client.post(_url(ready.application), headers=ORIGIN)
    second = await db_client.post(
        _url(ready.application), json={"deploy_method": "ssh_compose"}, headers=ORIGIN
    )

    assert (first.status_code, second.status_code) == (202, 202)
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["request_count"] == 1
    assert len(_jobs(db, ready.workspace)) == 1
    assert _audit(db, ready.application) == ["application.setup_pr_requested"]


async def test_another_method_while_requested_supersedes_the_waiting_request(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)
    first = await db_client.post(_url(ready.application), headers=ORIGIN)

    second = await db_client.post(
        _url(ready.application), json={"deploy_method": "custom"}, headers=ORIGIN
    )

    assert second.status_code == 202
    body = second.json()
    assert body["id"] == first.json()["id"]
    assert (body["status"], body["deploy_method"], body["request_count"]) == (
        "requested",
        "custom",
        2,
    )
    assert sorted(job.dedupe_key or "" for job in _jobs(db, ready.workspace)) == [
        f"{KIND}:{body['id']}:1",
        f"{KIND}:{body['id']}:2",
    ]
    assert _audit(db, ready.application) == ["application.setup_pr_requested"] * 2


async def test_a_retry_after_a_failure_keeps_the_pull_request_and_queues_a_new_job(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)
    await db_client.post(_url(ready.application), headers=ORIGIN)
    row = _row(db, ready.application)
    assert row is not None
    row.status, row.error_code, row.pr_number, row.pr_url = "failed", "github_error", 4, "u4"
    db.flush()

    response = await db_client.post(
        _url(ready.application), json={"deploy_method": "custom"}, headers=ORIGIN
    )

    assert response.status_code == 202
    body = response.json()
    assert (body["status"], body["request_count"], body["deploy_method"]) == (
        "requested",
        2,
        "custom",
    )
    assert (body["pr_number"], body["pr_url"], body["error_code"]) == (4, "u4", None)
    assert sorted(job.dedupe_key or "" for job in _jobs(db, ready.workspace)) == [
        f"{KIND}:{body['id']}:1",
        f"{KIND}:{body['id']}:2",
    ]


@pytest.mark.parametrize("role", [Role.VIEWER, Role.REVIEWER])
async def test_viewer_and_reviewer_get_403_and_nothing_is_written(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, role)

    response = await db_client.post(_url(ready.application), headers=ORIGIN)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert _row(db, ready.application) is None
    assert _jobs(db, ready.workspace) == []


async def test_another_workspaces_application_is_404(db_client: AsyncClient, db: Session) -> None:
    other = _ready(db)
    mine = make_workspace(db)
    make_integration(db, mine)
    _as(db_client, db, mine, Role.ADMIN)

    post = await db_client.post(_url(other.application), headers=ORIGIN)
    get = await db_client.get(_url(other.application))

    assert (post.status_code, get.status_code) == (404, 404)
    assert _row(db, other.application) is None
    assert _jobs(db, other.workspace) == [] and _jobs(db, mine) == []


async def test_an_archived_application_is_409(db_client: AsyncClient, db: Session) -> None:
    ready = _ready(db)
    ready.application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"
    assert _jobs(db, ready.workspace) == []


@pytest.mark.parametrize(
    "integration_status",
    [None, IntegrationStatus.PENDING, IntegrationStatus.DISCONNECTED],
    ids=["none", "pending", "disconnected"],
)
async def test_without_an_active_installation_it_is_409(
    db_client: AsyncClient, db: Session, integration_status: IntegrationStatus | None
) -> None:
    workspace = make_workspace(db)
    if integration_status is not None:
        make_integration(db, workspace, status=integration_status)
    application = make_application(db, workspace)
    application.repository_id = 5
    make_standard_environments(db, application)
    _as(db_client, db, workspace, Role.ADMIN)

    response = await db_client.post(_url(application), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "github_not_connected"
    assert _jobs(db, workspace) == []


async def test_without_a_repository_id_it_is_409(db_client: AsyncClient, db: Session) -> None:
    ready = _ready(db)
    ready.application.repository_id = None
    db.flush()
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "repository_id_required"
    assert _jobs(db, ready.workspace) == []


async def test_a_repository_outside_the_installations_account_is_409(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    ready.application.repository_owner = "someone-else"
    db.flush()
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "repository_not_in_installation"
    assert _jobs(db, ready.workspace) == []


@pytest.mark.parametrize(
    ("update", "field", "code", "secret"),
    [
        ({"site_origin": "http://rg-secret-host.internal"}, "site_origin", "invalid", "rg-secret"),
        ({"github_oidc_audience": None}, "oidc_audience", "not_configured", None),
        ({"github_app_slug": None}, "dispatch_actor", "not_configured", None),
        ({"github_oidc_audience": "aud ience-secret"}, "oidc_audience", "invalid", "ience-secret"),
    ],
    ids=["http origin", "audience unset", "slug unset", "bad audience"],
)
async def test_unrenderable_settings_are_409_with_the_field_and_never_the_value(
    db_client: AsyncClient,
    db_app: FastAPI,
    db: Session,
    update: dict[str, Any],
    field: str,
    code: str,
    secret: str | None,
) -> None:
    db_app.state.settings = db_app.state.settings.model_copy(update=update)
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application), headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]) == (
        "setup_not_renderable",
        {"field": field, "code": code},
    )
    if secret is not None:
        assert secret not in response.text
    assert _row(db, ready.application) is None
    assert _jobs(db, ready.workspace) == []


async def test_without_the_origin_header_it_is_403(db_client: AsyncClient, db: Session) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application))

    assert response.status_code == 403
    assert _jobs(db, ready.workspace) == []


@pytest.mark.parametrize(
    "body", [{"deploy_method": "kubernetes"}, {"branch": "main"}], ids=["method", "extra field"]
)
async def test_an_unknown_method_or_field_is_422(
    db_client: AsyncClient, db: Session, body: dict[str, str]
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.ADMIN)

    response = await db_client.post(_url(ready.application), json=body, headers=ORIGIN)

    assert response.status_code == 422
    assert _jobs(db, ready.workspace) == []


# --- GET /applications/{id}/setup-pr --------------------------------------------------------


async def test_a_viewer_reads_it_and_none_requested_is_404(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    _as(db_client, db, ready.workspace, Role.VIEWER)

    assert (await db_client.get(_url(ready.application))).status_code == 404

    _as(db_client, db, ready.workspace, Role.ADMIN)
    created = await db_client.post(_url(ready.application), headers=ORIGIN)
    _as(db_client, db, ready.workspace, Role.VIEWER)
    response = await db_client.get(_url(ready.application))

    assert response.status_code == 200
    assert response.json()["id"] == created.json()["id"]


# --- the worker job -------------------------------------------------------------------------


class FakeOpener:
    """``SetupPullRequestOpener``: records the call, answers with a pull request or an error."""

    def __init__(self, *, error: Exception | None = None, before_answer: Any = None) -> None:
        self.error = error
        self.before_answer = before_answer
        self.calls: list[dict[str, Any]] = []

    async def open_setup_pull_request(
        self,
        installation_id: int,
        *,
        repository_id: int,
        owner: str,
        files: Sequence[SetupFile],
        commit_message: str,
        title: str,
        body: str,
    ) -> OpenedPullRequest:
        self.calls.append(
            {
                "installation_id": installation_id,
                "repository_id": repository_id,
                "owner": owner,
                "files": {f.path: f.content for f in files},
                "body": body,
            }
        )
        if callable(self.before_answer):
            self.before_answer()
        if self.error is not None:
            raise self.error
        return OpenedPullRequest(21, "https://github.com/octo/repo/pull/21", "main")


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now


def _worker(db: Session, opener: Any, clock: Clock | None = None) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={KIND: open_setup_pr_spec(opener, _settings())},
        config=CONFIG,
        clock=clock or Clock(),
    )


async def _requested(db_client: AsyncClient, db: Session, ready: Ready, **body: str) -> str:
    _as(db_client, db, ready.workspace, Role.ADMIN)
    response = await db_client.post(_url(ready.application), json=body, headers=ORIGIN)
    assert response.status_code == 202, response.text
    return str(response.json()["id"])


def _expected_deploy(ready: Ready, method: str = "ssh_compose") -> str:
    return render_setup(
        SetupParams(
            repository_owner=ready.application.repository_owner,
            repository_name=ready.application.repository_name,
            environments=("development", "staging", "production"),
            site_origin=PUBLIC_ORIGIN,
            oidc_audience=AUDIENCE,
            dispatch_actor=f"{SLUG}[bot]",
            deploy_method=method,
        )
    ).files[DEPLOY_WORKFLOW_PATH]


async def test_the_job_opens_the_pull_request_and_stores_its_number_and_url(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)
    opener = FakeOpener()

    assert await _worker(db, opener).run_once() == 1

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.pr_number, row.pr_url, row.base_branch) == (
        "opened",
        21,
        "https://github.com/octo/repo/pull/21",
        "main",
    )
    (call,) = opener.calls
    assert call["installation_id"] == ready.integration.installation_id
    assert call["repository_id"] == ready.application.repository_id
    assert call["files"] == {DEPLOY_WORKFLOW_PATH: _expected_deploy(ready)}
    assert "register:" in call["body"] and "```yaml" in call["body"]
    assert _audit(db, ready.application) == [
        "application.setup_pr_opened",
        "application.setup_pr_requested",
    ]
    (job,) = _jobs(db, ready.workspace)
    assert job.status == JobStatus.DONE.value


async def test_the_job_against_github_commits_the_rendered_workflow_to_the_setup_branch(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready, deploy_method="custom")
    repo = f"/repos/octo/{ready.application.repository_name}"
    token_route(gh, ready.integration.installation_id)
    gh.get(f"/repositories/{ready.application.repository_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": ready.application.repository_id,
                "name": ready.application.repository_name,
                "owner": {"login": "octo"},
                "default_branch": "trunk",
            },
        )
    )
    gh.get(f"{repo}/git/ref/heads/trunk").mock(
        return_value=httpx.Response(200, json={"object": {"sha": "b"}})
    )
    gh.get(f"{repo}/git/commits/b").mock(
        return_value=httpx.Response(200, json={"tree": {"sha": "t"}})
    )
    trees = gh.post(f"{repo}/git/trees").mock(return_value=httpx.Response(201, json={"sha": "t2"}))
    gh.post(f"{repo}/git/commits").mock(return_value=httpx.Response(201, json={"sha": "c2"}))
    gh.get(f"{repo}/git/ref/heads/releaseguard/setup").mock(return_value=httpx.Response(404))
    refs = gh.post(f"{repo}/git/refs").mock(return_value=httpx.Response(201, json={}))
    gh.get(f"{repo}/pulls").mock(return_value=httpx.Response(200, json=[]))
    pulls = gh.post(f"{repo}/pulls").mock(
        return_value=httpx.Response(201, json={"number": 3, "html_url": "https://gh/pull/3"})
    )

    await _worker(db, make_client()).run_once()

    (entry,) = json.loads(trees.calls[0].request.content)["tree"]
    assert entry["path"] == DEPLOY_WORKFLOW_PATH
    assert entry["content"] == _expected_deploy(ready, "custom")
    assert json.loads(refs.calls[0].request.content)["ref"] == "refs/heads/releaseguard/setup"
    pull = json.loads(pulls.calls[0].request.content)
    assert (pull["head"], pull["base"]) == ("releaseguard/setup", "trunk")
    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.pr_number, row.base_branch) == ("opened", 3, "trunk")


async def test_a_missing_permission_stores_the_link_and_no_pull_request(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    await _worker(db, FakeOpener(error=GitHubNeedsPermissionError(422))).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert row.status == "needs_permission"
    assert row.permission_url == (
        f"https://github.com/settings/installations/{ready.integration.installation_id}"
    )
    assert (row.pr_number, row.pr_url) == (None, None)
    assert "application.setup_pr_needs_permission" in _audit(db, ready.application)
    (job,) = _jobs(db, ready.workspace)
    assert job.status == JobStatus.DONE.value  # not retried: an Admin must act first


async def test_a_refused_setup_branch_fails_without_retrying(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    await _worker(db, FakeOpener(error=SetupBranchRefusedError())).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code, row.pr_number) == ("failed", "branch_refused", None)
    assert "application.setup_pr_failed" in _audit(db, ready.application)
    (job,) = _jobs(db, ready.workspace)
    assert job.status == JobStatus.DONE.value


async def test_another_github_refusal_fails_as_github_refused(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    await _worker(db, FakeOpener(error=GitHubPermanentError(404))).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "github_refused")


async def test_a_github_error_is_retried_with_backoff_then_shown_as_failed(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)
    opener = FakeOpener(error=GitHubTransientError(502))
    clock = Clock()
    worker = _worker(db, opener, clock)

    await worker.run_once()
    row = _row(db, ready.application)
    assert row is not None and row.status == "requested"  # retried, still waiting
    (job,) = _jobs(db, ready.workspace)
    assert job.status == JobStatus.PENDING.value and job.run_after > clock.now

    for _ in range(job.max_attempts - 1):
        clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)
        await worker.run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "github_error")
    assert len(opener.calls) == job.max_attempts
    assert _jobs(db, ready.workspace)[0].status == JobStatus.DEAD.value
    assert "application.setup_pr_failed" in _audit(db, ready.application)


async def test_a_stale_attempt_writes_nothing(db_client: AsyncClient, db: Session) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)
    row = _row(db, ready.application)
    assert row is not None
    row.request_count = 2  # a newer request took over (its own job carries 2)
    db.flush()
    opener = FakeOpener()

    await _worker(db, opener).run_once()

    assert opener.calls == []
    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.pr_number) == ("requested", None)
    assert _audit(db, ready.application) == ["application.setup_pr_requested"]


async def test_an_outcome_for_an_older_request_is_not_recorded(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    def newer_request() -> None:
        row = _row(db, ready.application)
        assert row is not None
        row.request_count = 2
        db.flush()

    await _worker(db, FakeOpener(before_answer=newer_request)).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.pr_number) == ("requested", None)


@pytest.mark.parametrize("reconnect", [False, True], ids=["disconnected", "another-installation"])
async def test_a_disconnect_during_the_call_fails_it_but_keeps_the_pull_request(
    db_client: AsyncClient, db: Session, reconnect: bool
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    def disconnect() -> None:
        ready.integration.status = IntegrationStatus.DISCONNECTED.value
        db.flush()
        if reconnect:  # another installation became the workspace's active one meanwhile
            make_integration(db, ready.workspace)

    await _worker(db, FakeOpener(before_answer=disconnect)).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "github_not_connected")
    # The pull request exists on GitHub: where it is stays known.
    assert (row.pr_number, row.pr_url, row.base_branch) == (
        21,
        "https://github.com/octo/repo/pull/21",
        "main",
    )
    assert "application.setup_pr_opened" not in _audit(db, ready.application)


async def test_a_repository_the_installation_cannot_reach_fails_without_retrying(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)

    await _worker(db, FakeOpener(error=GitHubRepositoryNotInInstallationError(422))).run_once()

    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "repository_not_in_installation")
    (job,) = _jobs(db, ready.workspace)
    assert job.status == JobStatus.DONE.value


async def test_an_application_archived_before_the_job_runs_is_failed_without_github(
    db_client: AsyncClient, db: Session
) -> None:
    ready = _ready(db)
    await _requested(db_client, db, ready)
    ready.application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    opener = FakeOpener()

    await _worker(db, opener).run_once()

    assert opener.calls == []
    row = _row(db, ready.application)
    assert row is not None
    assert (row.status, row.error_code) == ("failed", "application_archived")
