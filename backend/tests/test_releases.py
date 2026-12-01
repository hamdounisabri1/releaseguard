"""Release registration (SCRUM-37): CI with a GitHub OIDC token (ADR-0006) and the manual
fallback. Every refused request is checked to write nothing.
"""

import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from jwt import PyJWK
from jwt.exceptions import PyJWKClientConnectionError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_oidc_verifier
from app.core.oidc import OidcVerifier
from app.core.permissions import Role
from app.models import Application, AuditLog, Deployment, Job, Workspace
from app.models.enums import ActorType, ApplicationStatus, DeploymentStatus, EnvironmentType
from tests.conftest import SITE_ORIGIN, client_for, sign_in
from tests.factories import (
    digest,
    make_application,
    make_deployment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.oidc_keys import AUDIENCE, KID, RUN_ID, SHA, LocalKeys, ci_claims
from tests.snapshots import table_counts

CI = "/api/v1/releases/ci"
MANUAL = "/api/v1/releases"
ORIGIN = {"Origin": SITE_ORIGIN}
KEYS = LocalKeys()


# --- Fixtures and builders ------------------------------------------------------------------


def _verifier(audience: str | None = AUDIENCE) -> OidcVerifier:
    return OidcVerifier(audience, KEYS)


@pytest.fixture
async def ci_client(db_app: FastAPI) -> AsyncIterator[AsyncClient]:
    db_app.dependency_overrides[get_oidc_verifier] = _verifier
    async with client_for(db_app) as client:
        yield client


def _app(db: Session, workspace: Workspace | None = None) -> Application:
    application = make_application(db, workspace or make_workspace(db))
    application.repository_id = uuid.uuid4().int % 10**9 + 1
    db.flush()
    return application


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "version": "1.4.0",
        "commit_sha": SHA,
        "branch": "main",
        "image_repository": "ghcr.io/octo-org/taskflow",
        "image_tag": "1.4.0",
        "image_digest": digest("1.4.0"),
        "workflow_run_id": RUN_ID,
    }
    body.update(overrides)
    return body


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _post_ci(
    client: AsyncClient,
    application: Application,
    *,
    claims: dict[str, Any] | None = None,
    **body: Any,
) -> Any:
    token = KEYS.sign(claims if claims is not None else ci_claims(application))
    return await client.post(CI, json=_body(**body), headers=_bearer(token))


# --- CI: success, replay, conflicts ---------------------------------------------------------


async def test_a_valid_token_registers_the_release(ci_client: AsyncClient, db: Session) -> None:
    application = _app(db)

    response = await _post_ci(ci_client, application)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["application_id"] == str(application.id)
    assert (body["version"], body["commit_sha"]) == ("1.4.0", SHA)
    assert body["image_digest"] == digest("1.4.0")
    assert body["source"] == "ci"
    assert body["created_by"] is None
    assert body["workflow_run_id"] == RUN_ID
    repository = f"{application.repository_owner}/{application.repository_name}"
    assert body["workflow_url"] == f"https://github.com/{repository}/actions/runs/{RUN_ID}"

    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == uuid.UUID(body["id"]))).one()
    assert (audit.action, audit.actor_type, audit.actor_id) == (
        "release.registered",
        ActorType.CI.value,
        None,
    )
    assert audit.workspace_id == application.workspace_id
    assert audit.details_json["github_actor"] == "octocat"
    assert audit.details_json["workflow_run_id"] == RUN_ID


async def test_a_release_from_a_tag_is_accepted(ci_client: AsyncClient, db: Session) -> None:
    application = _app(db)
    repository = f"{application.repository_owner}/{application.repository_name}"
    claims = ci_claims(
        application,
        workflow_ref=f"{repository}/.github/workflows/ci.yml@refs/tags/v1.4.0",
        ref="refs/tags/v1.4.0",
    )

    response = await _post_ci(ci_client, application, claims=claims, branch=None)

    assert response.status_code == 201, response.text
    assert response.json()["branch"] is None  # from the token's ref, not the body


async def test_one_ci_run_registers_one_version(ci_client: AsyncClient, db: Session) -> None:
    application = _app(db)
    await _post_ci(ci_client, application)
    before = table_counts(db)

    # The same run's token (valid for minutes) reused for another version and digest.
    response = await _post_ci(ci_client, application, version="6.6.6", image_digest=digest("x"))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "release_version_exists"
    assert table_counts(db) == before


async def test_a_ci_retry_of_the_same_build_returns_the_release(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    first = await _post_ci(ci_client, application)
    before = table_counts(db)

    again = await _post_ci(ci_client, application)

    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert table_counts(db) == before  # no second row, no second audit entry


async def test_the_same_version_with_another_digest_is_409(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    await _post_ci(ci_client, application)
    before = table_counts(db)

    response = await _post_ci(ci_client, application, image_digest=digest("rebuilt"))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "release_version_exists"
    assert table_counts(db) == before


# --- CI: the token itself (401) -------------------------------------------------------------


def _expired(application: Application) -> str:
    now = int(time.time())
    return KEYS.sign(ci_claims(application, iat=now - 900, nbf=now - 900, exp=now - 120))


TOKENS: dict[str, Callable[[Application], str]] = {
    "expired": _expired,
    "wrong_audience": lambda a: KEYS.sign(ci_claims(a, aud="another-service")),
    "wrong_issuer": lambda a: KEYS.sign(ci_claims(a, iss="https://evil.example")),
    "foreign_signature": lambda a: KEYS.sign(ci_claims(a), other_key=True),
    "unknown_key_id": lambda a: KEYS.sign(ci_claims(a), kid="rotated-away"),
    "missing_repository_id": lambda a: KEYS.sign(ci_claims(a, repository_id=None)),
    "missing_exp": lambda a: KEYS.sign(ci_claims(a, exp=None)),
    "missing_ref": lambda a: KEYS.sign(ci_claims(a, ref=None)),
    "alg_none": lambda a: jwt.encode(ci_claims(a), "", algorithm="none", headers={"kid": KID}),
    "not_a_jwt": lambda a: "not.a.jwt",
}


@pytest.mark.parametrize("case", sorted(TOKENS))
async def test_a_bad_token_is_401_and_writes_nothing(
    ci_client: AsyncClient, db: Session, case: str
) -> None:
    application = _app(db)
    before = table_counts(db)

    response = await ci_client.post(CI, json=_body(), headers=_bearer(TOKENS[case](application)))

    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "invalid_oidc_token"
    assert response.headers["www-authenticate"] == "Bearer"
    assert table_counts(db) == before


async def test_no_token_is_401_before_the_body_is_looked_at(
    ci_client: AsyncClient, db: Session
) -> None:
    response = await ci_client.post(CI, json={"anything": True})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_oidc_token"


async def test_without_a_configured_audience_every_token_is_refused(
    db_app: FastAPI, db: Session
) -> None:
    db_app.dependency_overrides[get_oidc_verifier] = lambda: _verifier(audience=None)
    application = _app(db)
    async with client_for(db_app) as client:
        response = await _post_ci(client, application)

    assert response.status_code == 401
    assert table_counts(db)["releases"] == 0


async def test_an_unreachable_jwks_is_503(db_app: FastAPI, db: Session) -> None:
    class Unreachable:
        def get_signing_key_from_jwt(self, token: str) -> PyJWK:
            raise PyJWKClientConnectionError("Fail to fetch data from the url")

    db_app.dependency_overrides[get_oidc_verifier] = lambda: OidcVerifier(AUDIENCE, Unreachable())
    application = _app(db)
    async with client_for(db_app) as client:
        response = await _post_ci(client, application)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "oidc_unavailable"


# --- CI: binding the claims to the application (403) ----------------------------------------


def _binding_cases(application: Application) -> dict[str, dict[str, Any]]:
    repository = f"{application.repository_owner}/{application.repository_name}"
    workflow = f"{repository}/.github/workflows"
    return {
        "unknown_repository": {"repository_id": "999999999999"},
        "other_workflow_file": {"workflow_ref": f"{workflow}/release.yml@refs/heads/main"},
        "pull_request_ref": {"workflow_ref": f"{workflow}/ci.yml@refs/pull/7/merge"},
        "feature_branch": {"workflow_ref": f"{workflow}/ci.yml@refs/heads/feature"},
        "workflow_of_another_repository": {
            "workflow_ref": "evil/fork/.github/workflows/ci.yml@refs/heads/main"
        },
        "sha_mismatch": {"sha": "0" * 40},
        "run_id_mismatch": {"run_id": "1"},
        # Runs the default branch's workflow file, but can build a fork's code.
        "pull_request_target_event": {"event_name": "pull_request_target"},
        "workflow_run_event": {"event_name": "workflow_run"},
        "branch_mismatch": {"ref": "refs/heads/feature"},  # the body says main
    }


@pytest.mark.parametrize(
    "case",
    [
        "unknown_repository",
        "other_workflow_file",
        "pull_request_ref",
        "feature_branch",
        "workflow_of_another_repository",
        "sha_mismatch",
        "run_id_mismatch",
        "pull_request_target_event",
        "workflow_run_event",
        "branch_mismatch",
    ],
)
async def test_a_token_bound_to_something_else_is_403_and_writes_nothing(
    ci_client: AsyncClient, db: Session, case: str
) -> None:
    application = _app(db)
    claims = ci_claims(application, **_binding_cases(application)[case])
    before = table_counts(db)

    response = await _post_ci(ci_client, application, claims=claims)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "oidc_binding_mismatch"
    assert table_counts(db) == before


async def test_an_archived_application_gets_no_ci_releases(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    claims = ci_claims(application)
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    response = await _post_ci(ci_client, application, claims=claims)

    assert response.status_code == 403


async def test_a_repository_bound_in_two_workspaces_is_ambiguous(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    twin = make_application(db, make_workspace(db))
    twin.repository_id = application.repository_id
    db.flush()
    before = table_counts(db)

    response = await _post_ci(ci_client, application)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "repository_ambiguous"
    assert table_counts(db) == before


# --- CI: body validation (422) --------------------------------------------------------------


@pytest.mark.parametrize(
    "override",
    [
        {"image_digest": "ghcr.io/octo-org/taskflow:latest"},
        {"image_digest": "latest"},
        {"image_digest": "sha256:" + "A" * 64},
        {"image_digest": "sha256:" + "a" * 63},
        {"commit_sha": "abc123"},
        {"version": "../../etc"},
        {"image_repository": "GHCR.io/Octo/TaskFlow"},
        {"image_tag": "bad tag"},
        {"workflow_run_id": 0},
        {"source": "manual"},
    ],
)
async def test_a_malformed_ci_body_is_422(
    ci_client: AsyncClient, db: Session, override: dict[str, Any]
) -> None:
    application = _app(db)
    before = table_counts(db)

    response = await _post_ci(ci_client, application, **override)

    assert response.status_code == 422, response.text
    assert table_counts(db) == before


# --- Manual registration --------------------------------------------------------------------


def _as(client: AsyncClient, db: Session, role: Role, workspace: Workspace) -> uuid.UUID:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user.id


def _manual_body(application: Application, **overrides: Any) -> dict[str, Any]:
    body = _body(application_id=str(application.id), release_notes="First cut")
    del body["workflow_run_id"]
    body.update(overrides)
    return body


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_admin_or_developer_registers_a_release_manually(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    user_id = _as(db_client, db, role, workspace)
    application = make_application(db, workspace)

    response = await db_client.post(MANUAL, json=_manual_body(application), headers=ORIGIN)

    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["source"], body["created_by"]) == ("manual", str(user_id))
    assert body["workflow_url"] is None
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == uuid.UUID(body["id"]))).one()
    assert (audit.action, audit.actor_id) == ("release.registered", user_id)


@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER])
async def test_reviewer_or_viewer_cannot_register_a_release(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, role, workspace)
    application = make_application(db, workspace)
    before = table_counts(db)

    response = await db_client.post(MANUAL, json=_manual_body(application), headers=ORIGIN)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_another_workspaces_application_is_404(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN, make_workspace(db))
    foreign = make_application(db, make_workspace(db))
    before = table_counts(db)

    response = await db_client.post(MANUAL, json=_manual_body(foreign), headers=ORIGIN)

    assert response.status_code == 404
    assert table_counts(db) == before


async def test_an_archived_application_is_409(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.DEVELOPER, workspace)
    application = make_application(db, workspace)
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    response = await db_client.post(MANUAL, json=_manual_body(application), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"


async def test_a_duplicate_manual_version_is_409(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.DEVELOPER, workspace)
    application = make_application(db, workspace)
    existing = make_release(db, application, version="2.0.0")
    before = table_counts(db)

    response = await db_client.post(
        MANUAL,
        json=_manual_body(application, version="2.0.0", image_digest=existing.image_digest),
        headers=ORIGIN,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "release_version_exists"
    assert table_counts(db) == before


async def test_a_manual_release_needs_a_digest(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.DEVELOPER, workspace)
    application = make_application(db, workspace)

    response = await db_client.post(
        MANUAL, json=_manual_body(application, image_digest="taskflow:latest"), headers=ORIGIN
    )

    assert response.status_code == 422


# --- Auto-deploy on release (SCRUM-46) ------------------------------------------------------


def _deployments(db: Session, release_id: str) -> list[Deployment]:
    return list(
        db.scalars(select(Deployment).where(Deployment.release_id == uuid.UUID(release_id)))
    )


async def test_a_ci_release_is_queued_for_development_at_once(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    environments = make_standard_environments(db, application)

    response = await _post_ci(ci_client, application)

    assert response.status_code == 201, response.text
    [deployment] = _deployments(db, response.json()["id"])
    assert deployment.environment_id == environments[EnvironmentType.DEVELOPMENT].id
    assert (deployment.status, deployment.requested_by) == ("queued", None)
    assert deployment.policy_snapshot["auto_deploy_on_release"] is True
    dispatch = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment.id}")
    ).one()
    assert dispatch.workspace_id == application.workspace_id
    # Staging and production wait for a request.
    again = await _post_ci(ci_client, application)
    assert again.status_code == 200
    assert len(_deployments(db, response.json()["id"])) == 1  # a replay deploys nothing new


async def test_a_manual_release_auto_deploys_too(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.DEVELOPER, workspace)
    application = make_application(db, workspace)
    make_standard_environments(db, application)

    response = await db_client.post(MANUAL, json=_manual_body(application), headers=ORIGIN)

    assert response.status_code == 201
    [deployment] = _deployments(db, response.json()["id"])
    assert deployment.status == "queued"


async def test_a_busy_development_environment_skips_the_auto_deploy(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    environments = make_standard_environments(db, application)
    development = environments[EnvironmentType.DEVELOPMENT]
    make_deployment(db, make_release(db, application), development, DeploymentStatus.DEPLOYING)

    response = await _post_ci(ci_client, application)

    assert response.status_code == 201  # the release still registers
    assert _deployments(db, response.json()["id"]) == []
    skipped = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "deployment.auto_deploy_skipped",
            AuditLog.target_id == development.id,
        )
    ).one()
    assert skipped.details_json["reason"] == "environment_busy"


async def test_without_an_auto_deploy_policy_nothing_is_queued(
    ci_client: AsyncClient, db: Session
) -> None:
    application = _app(db)
    environments = make_standard_environments(db, application)
    environments[EnvironmentType.DEVELOPMENT].policy = {"auto_deploy_on_release": False}
    db.flush()

    response = await _post_ci(ci_client, application)

    assert _deployments(db, response.json()["id"]) == []


# --- Reading releases (SCRUM-48) ---


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_lists_an_applications_releases_newest_first(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, role, workspace)
    application = make_application(db, workspace)
    older = make_release(db, application, version="1.0.0")
    newer = make_release(db, application, version="1.1.0")
    newer.created_at = older.created_at + timedelta(minutes=1)
    make_release(db, make_application(db, workspace, name="Other"))  # another application's
    db.flush()

    response = await db_client.get(f"/api/v1/applications/{application.id}/releases")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["version"] for item in body["items"]] == ["1.1.0", "1.0.0"]
    assert (body["total"], body["page"], body["page_size"]) == (2, 1, 20)


async def test_the_release_list_pages(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.VIEWER, workspace)
    application = make_application(db, workspace)
    for n in range(3):
        make_release(db, application, version=f"2.0.{n}")

    response = await db_client.get(
        f"/api/v1/applications/{application.id}/releases", params={"page": 2, "page_size": 2}
    )

    body = response.json()
    assert (len(body["items"]), body["total"], body["page"]) == (1, 3, 2)


async def test_another_workspaces_release_list_is_404(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN, make_workspace(db))
    foreign = make_application(db, make_workspace(db))
    make_release(db, foreign)

    response = await db_client.get(f"/api/v1/applications/{foreign.id}/releases")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_one_release_shows_its_build(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, Role.VIEWER, workspace)
    release = make_release(db, make_application(db, workspace), version="3.1.4")

    response = await db_client.get(f"/api/v1/releases/{release.id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["version"], body["image_digest"], body["commit_sha"]) == (
        "3.1.4",
        release.image_digest,
        release.commit_sha,
    )


@pytest.mark.parametrize("foreign", [True, False], ids=["another-workspace", "unknown"])
async def test_a_release_outside_the_workspace_is_404(
    db_client: AsyncClient, db: Session, foreign: bool
) -> None:
    _as(db_client, db, Role.ADMIN, make_workspace(db))
    release_id = (
        make_release(db, make_application(db, make_workspace(db))).id if foreign else uuid.uuid4()
    )

    response = await db_client.get(f"/api/v1/releases/{release_id}")

    assert response.status_code == 404
