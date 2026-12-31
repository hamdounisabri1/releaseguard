"""The GitHub App manifest flow, API half (SCRUM-130, ADR-0009): the manifest, a single-use state
bound to the session, and the callback that hands GitHub's code to the worker.
"""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, Job
from app.models.integrations import GitHubAppRegistration, InstanceSettingName
from app.schemas.jobs import JobKind
from app.services import instance_settings_service
from app.services.github_app_manifest_service import build_manifest
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_workspace, make_workspace_user
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
BASE = "/api/v1/integrations/github/app"
KEY = base64.b64encode(b"K" * 32).decode()
CODE = "manifest-code-1"


def _env(db_app: FastAPI, **update: Any) -> None:
    """Change the environment's settings (the manifest routes read ``env_settings``)."""
    db_app.state.env_settings = db_app.state.env_settings.model_copy(update=update)
    db_app.state.settings = db_app.state.env_settings


@pytest.fixture(autouse=True)
def _configured(db_app: FastAPI) -> None:
    _env(db_app, github_app_id=None, secrets_encryption_key=SecretStr(KEY))


def _as(client: AsyncClient, db: Session, role: Role = Role.ADMIN) -> Any:
    workspace = make_workspace(db)
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user, workspace


async def _start(client: AsyncClient, **body: Any) -> dict[str, Any]:
    response = await client.post(f"{BASE}/manifest", json=body or None, headers=ORIGIN)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def _callback(client: AsyncClient, state: str, code: str = CODE) -> Any:
    return await client.post(
        f"{BASE}/callback", json={"code": code, "state": state}, headers=ORIGIN
    )


def _jobs(db: Session) -> list[Job]:
    return list(
        db.scalars(select(Job).where(Job.kind == JobKind.CONVERT_GITHUB_APP_MANIFEST.value))
    )


def _registrations(db: Session) -> list[GitHubAppRegistration]:
    return list(
        db.scalars(select(GitHubAppRegistration).order_by(GitHubAppRegistration.created_at))
    )


async def test_start_returns_the_manifest_with_exactly_the_adr_0008_permissions(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)

    data = await _start(db_client)

    manifest = data["manifest"]
    assert manifest["default_permissions"] == {
        "actions": "write",
        "contents": "write",
        "pull_requests": "write",
        "workflows": "write",
        "metadata": "read",
    }
    assert manifest["default_events"] == ["workflow_run"]
    assert manifest["redirect_url"] == f"{SITE_ORIGIN}/setup/github-app"
    assert manifest["public"] is False
    # testserver is not a local host name, so the webhook is active.
    assert manifest["hook_attributes"]["active"] is True
    assert data["post_url"].endswith("/settings/apps/new")
    assert len(data["state"]) >= 16
    (row,) = _registrations(db)
    assert row.state_hash is not None and row.status == "awaiting_callback"
    assert "github_app.manifest_started" in db.scalars(select(AuditLog.action)).all()


async def test_start_for_an_organization_posts_to_the_organization_page(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)

    data = await _start(db_client, organization="acme-org")

    assert data["post_url"].endswith("/organizations/acme-org/settings/apps/new")


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:3000", "https://localhost", "https://127.0.0.1", "https://[::1]"],
)
def test_a_local_origin_has_no_webhook_and_no_events(db_app: FastAPI, origin: str) -> None:
    # GitHub checks a hook URL even when the hook is inactive, and refuses a local one.
    settings = db_app.state.settings

    manifest = build_manifest(settings.model_copy(update={"site_origin": origin}))

    assert "hook_attributes" not in manifest
    assert "default_events" not in manifest
    assert "/github/webhooks" not in json.dumps(manifest)
    assert manifest["default_permissions"] == build_manifest(settings)["default_permissions"]


def test_a_real_host_has_an_active_webhook_for_workflow_runs(db_app: FastAPI) -> None:
    manifest = build_manifest(db_app.state.settings)

    assert manifest["hook_attributes"] == {
        "url": f"{SITE_ORIGIN}/api/v1/github/webhooks",
        "active": True,
    }
    assert manifest["default_events"] == ["workflow_run"]


@pytest.mark.parametrize("organization", ["-bad", "a b", "x" * 40, "a/b"])
async def test_start_refuses_a_bad_organization_name(
    db_client: AsyncClient, db: Session, organization: str
) -> None:
    _as(db_client, db)
    before = table_counts(db)

    response = await db_client.post(
        f"{BASE}/manifest", json={"organization": organization}, headers=ORIGIN
    )

    assert response.status_code == 422
    assert table_counts(db) == before


async def test_callback_claims_the_state_queues_one_conversion_and_status_shows_converting(
    db_client: AsyncClient, db: Session
) -> None:
    _user, workspace = _as(db_client, db)
    state = (await _start(db_client))["state"]

    response = await _callback(db_client, state)

    assert response.status_code == 202
    (job,) = _jobs(db)
    assert job.workspace_id == workspace.id
    (row,) = _registrations(db)
    assert row.status == "converting" and row.state_hash is None and row.code == CODE
    assert str(row.id) in str(job.payload)
    assert "github_app.manifest_callback" in db.scalars(select(AuditLog.action)).all()

    status = await db_client.get(BASE)
    assert status.status_code == 200
    body = status.json()
    assert body["available"] is False and body["source"] is None
    assert body["registration"]["status"] == "converting"
    for secret in (CODE, state, "state_hash", "code"):
        assert secret not in status.text
    audit_details = " ".join(str(d) for d in db.scalars(select(AuditLog.details_json)).all())
    assert CODE not in audit_details and state not in audit_details


async def test_replayed_state_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)
    state = (await _start(db_client))["state"]
    assert (await _callback(db_client, state)).status_code == 202
    before = table_counts(db)

    response = await _callback(db_client, state)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_manifest_state"
    assert table_counts(db) == before


async def test_state_of_another_session_is_refused(db_client: AsyncClient, db: Session) -> None:
    user, workspace = _as(db_client, db)
    state = (await _start(db_client))["state"]
    sign_in(db_client, db, user.id, workspace.id)  # a new session for the same user
    before = table_counts(db)

    response = await _callback(db_client, state)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_manifest_state"
    assert table_counts(db) == before
    assert _jobs(db) == []


async def test_expired_state_is_refused(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    state = (await _start(db_client))["state"]
    db.execute(
        update(GitHubAppRegistration).values(
            state_expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    before = table_counts(db)

    response = await _callback(db_client, state)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_unknown_state_is_refused(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    await _start(db_client)
    before = table_counts(db)

    response = await _callback(db_client, "U" * 43)

    assert response.status_code == 403
    assert table_counts(db) == before


@pytest.mark.parametrize(
    "body",
    [{"code": CODE}, {"state": "S" * 43}, {"code": "bad code!", "state": "S" * 43}, {}],
)
async def test_callback_without_a_valid_code_and_state_is_422(
    db_client: AsyncClient, db: Session, body: dict[str, str]
) -> None:
    _as(db_client, db)

    response = await db_client.post(f"{BASE}/callback", json=body, headers=ORIGIN)

    assert response.status_code == 422


@pytest.mark.parametrize("role", [Role.VIEWER, Role.DEVELOPER, Role.REVIEWER])
async def test_only_an_admin_may_use_the_manifest_flow(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    _as(db_client, db, role)
    before = table_counts(db)

    for method, path, body in (
        ("GET", BASE, None),
        ("POST", f"{BASE}/manifest", None),
        ("POST", f"{BASE}/callback", {"code": CODE, "state": "S" * 43}),
    ):
        response = await db_client.request(method, path, json=body, headers=ORIGIN)
        assert response.status_code == 403, path

    assert table_counts(db) == before
    assert _registrations(db) == []


async def test_env_configured_app_refuses_start_and_callback_and_is_unavailable(
    db_client: AsyncClient, db: Session, db_app: FastAPI
) -> None:
    _as(db_client, db)
    state = (await _start(db_client))["state"]
    _env(db_app, github_app_id=123)

    status = await db_client.get(BASE)
    start = await db_client.post(f"{BASE}/manifest", headers=ORIGIN)
    callback = await _callback(db_client, state)

    assert status.json()["available"] is False and status.json()["source"] == "env"
    assert start.status_code == 409 and start.json()["error"]["code"] == "github_app_configured"
    assert callback.status_code == 409
    assert callback.json()["error"]["code"] == "github_app_configured"
    assert _jobs(db) == []
    (row,) = _registrations(db)
    assert row.status == "failed" and row.failure_reason == "already_configured"
    assert row.code is None
    # The 409 still used the state up: a second try is a plain refusal.
    assert (await _callback(db_client, state)).status_code == 403


async def test_store_configured_app_refuses_start(
    db_client: AsyncClient, db: Session, db_app: FastAPI
) -> None:
    _as(db_client, db)
    instance_settings_service.put(
        db, db_app.state.settings, {InstanceSettingName.GITHUB_APP_ID: "4242"}
    )

    status = await db_client.get(BASE)
    start = await db_client.post(f"{BASE}/manifest", headers=ORIGIN)

    assert status.json()["source"] == "store" and status.json()["available"] is False
    assert start.status_code == 409 and start.json()["error"]["code"] == "github_app_configured"
    assert "4242" not in status.text


async def test_start_without_an_encryption_key_is_409(
    db_client: AsyncClient, db: Session, db_app: FastAPI
) -> None:
    _env(db_app, secrets_encryption_key=None)
    _as(db_client, db)
    before = table_counts(db)

    response = await db_client.post(f"{BASE}/manifest", headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "secrets_key_missing"
    assert (await db_client.get(BASE)).json()["available"] is False
    assert table_counts(db) == before


async def test_second_start_while_converting_is_409(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    state = (await _start(db_client))["state"]
    assert (await _callback(db_client, state)).status_code == 202

    response = await db_client.post(f"{BASE}/manifest", headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "github_app_conversion_in_progress"


async def test_a_callback_meeting_another_conversion_is_409_and_spends_its_state(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)
    state = (await _start(db_client))["state"]
    (mine,) = _registrations(db)
    # Another registration started at the same moment and is converting (a lost race).
    db.add(
        GitHubAppRegistration(
            workspace_id=mine.workspace_id,
            requested_by_user_id=mine.requested_by_user_id,
            status="converting",
            state_expires_at=mine.state_expires_at,
            code="other-code",
        )
    )
    db.flush()

    refused = await _callback(db_client, state)
    replayed = await _callback(db_client, state)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "github_app_conversion_in_progress"
    # The state was used up by the 409: a replay is refused like any spent state.
    assert replayed.status_code == 403
    assert replayed.json()["error"]["code"] == "invalid_manifest_state"
    db.refresh(mine)
    assert (mine.status, mine.failure_reason, mine.state_hash, mine.code) == (
        "failed",
        "conversion_in_progress",
        None,
        None,
    )
    assert _jobs(db) == []


async def test_a_new_start_supersedes_the_earlier_awaiting_state(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)
    first = (await _start(db_client))["state"]
    second = (await _start(db_client))["state"]

    refused = await _callback(db_client, first)
    accepted = await _callback(db_client, second)

    assert refused.status_code == 403
    assert accepted.status_code == 202
    statuses = [(r.status, r.failure_reason) for r in _registrations(db)]
    assert statuses == [("failed", "superseded"), ("converting", None)]
