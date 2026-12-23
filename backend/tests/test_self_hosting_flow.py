"""A self-hosted installation from nothing (SCRUM-135): setup token, first Admin, GitHub App
manifest flow, the worker's conversion, the encrypted store, system status and the heartbeat,
chained through the real routes and the real worker. GitHub is ``respx``; every secret is made
at run time. The single steps have their own tests (``test_setup``, ``test_github_app_*``,
``test_instance_settings``, ``test_heartbeat``, ``test_system_status``).
"""

import base64
import logging
import os
import secrets
import traceback
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from structlog.testing import capture_logs

from app.api.deps import get_db
from app.core.crypto import SecretsKeyError
from app.models import (
    Job,
    LoginAttempt,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.integrations import GitHubAppRegistration, GitHubAppRegistrationStatus
from app.repositories import instance_settings as store
from app.schemas.jobs import JobKind
from app.services import auth_service, instance_settings_service
from app.services.auth_service import SESSION_COOKIE
from app.services.system_status_service import DEV_START_COMMAND, START_COMMAND
from app.worker.__main__ import _check_instance_settings
from app.worker.heartbeat import Heartbeat
from app.worker.registry import build_registry
from app.worker.runner import Worker, WorkerConfig
from tests.conftest import SITE_ORIGIN, build_app, client_for, sign_in
from tests.snapshots import table_counts

SETUP = "/api/v1/setup"
APP = "/api/v1/integrations/github/app"
STATUS = "/api/v1/system/status"


def _key() -> SecretStr:
    return SecretStr(base64.b64encode(os.urandom(32)).decode())


def _converted_app() -> dict[str, Any]:
    """What GitHub answers for a manifest code, with secrets nothing else knows."""
    marker = "PRIVATE" + " KEY"
    return {
        "id": 424242,
        "slug": "releaseguard-acme",
        "client_id": f"Iv1.{secrets.token_hex(8)}",
        "client_secret": secrets.token_hex(20),
        "webhook_secret": secrets.token_hex(20),
        "pem": f"-----BEGIN {marker}-----\n{secrets.token_hex(32)}\n-----END {marker}-----\n",
    }


@pytest.fixture
def app(db: Session) -> FastAPI:
    application = build_app(secrets_encryption_key=_key(), github_app_id=None, ai_api_key=None)
    application.state.env_settings = application.state.settings
    application.dependency_overrides[get_db] = lambda: db
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with client_for(app) as test_client:
        test_client.headers["Origin"] = SITE_ORIGIN
        yield test_client


async def _setup(client: AsyncClient, token: str) -> Response:
    body = {
        "token": token,
        "workspace_name": "Acme",
        "workspace_slug": "acme",
        "admin_email": "admin@example.com",
        "admin_display_name": "Admin",
        "admin_password": secrets.token_urlsafe(24),
    }
    return await client.post(SETUP, json=body)


def _issue(db: Session) -> str:
    issued = auth_service.ensure_setup_token(db)
    assert issued is not None and issued.token is not None
    return issued.token


async def _first_admin(client: AsyncClient, db: Session) -> str:
    """Run the real first-run setup and keep the session it signs the Admin in with."""
    token = _issue(db)
    response = await _setup(client, token)
    assert response.status_code == 201, response.text
    # The cookie is Secure, which httpx won't send to http://testserver: set it as a plain one.
    session = response.cookies.get(SESSION_COOKIE)
    assert session is not None
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session)
    return token


async def _start_manifest(client: AsyncClient) -> str:
    response = await client.post(f"{APP}/manifest", json={})
    assert response.status_code == 201, response.text
    state: str = response.json()["state"]
    return state


async def _callback(client: AsyncClient, state: str, code: str) -> Response:
    return await client.post(f"{APP}/callback", json={"code": code, "state": state})


async def _run_worker(db: Session, app: FastAPI) -> None:
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs=build_registry(app.state.env_settings, None),
        config=WorkerConfig(),
    )
    await worker.run_once()


async def _status(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(STATUS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _conversion_jobs(db: Session) -> int:
    query = select(func.count()).select_from(Job)
    return db.scalar(query.where(Job.kind == JobKind.CONVERT_GITHUB_APP_MANIFEST)) or 0


def _registrations(db: Session) -> list[tuple[str, str | None]]:
    query = select(GitHubAppRegistration.status, GitHubAppRegistration.failure_reason)
    return [(status, reason) for status, reason in db.execute(query)]


def _accounts(db: Session) -> list[int]:
    return [
        db.scalar(select(func.count()).select_from(model)) or 0
        for model in (Workspace, User, WorkspaceMember)
    ]


async def _install_app(
    client: AsyncClient, db: Session, app: FastAPI, gh: respx.Router
) -> dict[str, Any]:
    """Setup, manifest start, callback and the worker's conversion: the App ends up stored."""
    await _first_admin(client, db)
    converted = _converted_app()
    code = secrets.token_urlsafe(20)
    gh.post(f"/app-manifests/{code}/conversions").respond(201, json=converted)
    state = await _start_manifest(client)
    assert (await _callback(client, state, code)).status_code == 202
    await _run_worker(db, app)
    return converted


async def test_installation_goes_from_setup_token_to_a_stored_app_and_a_watched_worker(
    client: AsyncClient,
    db: Session,
    app: FastAPI,
    gh: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = await _first_admin(client, db)
    before = table_counts(db)
    assert (await _setup(client, token)).status_code == 404  # the token and the route are spent
    assert table_counts(db) == before
    assert _accounts(db) == [1, 1, 1]

    empty = await _status(client)  # the setup session is an Admin's
    assert empty["github_app"]["configured"] is False
    assert empty["worker"]["status"] == "down"

    converted = _converted_app()
    code = secrets.token_urlsafe(20)
    conversion = gh.post(f"/app-manifests/{code}/conversions").respond(201, json=converted)
    state = await _start_manifest(client)
    assert (await _callback(client, state, code)).status_code == 202
    await _run_worker(db, app)

    assert conversion.call_count == 1
    assert _registrations(db) == [(GitHubAppRegistrationStatus.SUCCEEDED, None)]
    stored = instance_settings_service.read_all(db, app.state.env_settings)
    assert converted["client_secret"] in stored.values()
    assert converted["pem"] in stored.values()

    seen_at = datetime.now(UTC)
    heartbeat = Heartbeat(
        session=lambda: nullcontext(db),
        github=lambda: None,
        worker_id="host:1:1",
        clock=lambda: seen_at,
    )
    await heartbeat.beat()
    await heartbeat.wait_idle()

    up = await _status(client)
    assert up["github_app"]["configured"] is True
    assert up["github_app"]["source"] == "store"
    assert up["worker"]["status"] == "up"

    class _Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "_Later":
            return cls.fromtimestamp((seen_at + timedelta(seconds=61)).timestamp(), tz)

    monkeypatch.setattr("app.api.v1.system.datetime", _Later)
    down = await _status(client)
    assert down["worker"]["status"] == "down"
    assert down["worker"]["last_seen_at"] == up["worker"]["last_seen_at"]
    assert down["worker"]["start_command"] == START_COMMAND
    assert down["worker"]["dev_start_command"] == DEV_START_COMMAND


async def test_wrong_setup_token_creates_nothing_and_the_real_one_still_works(
    client: AsyncClient, db: Session
) -> None:
    token = _issue(db)
    before = table_counts(db)

    response = await _setup(client, secrets.token_urlsafe(32))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_setup_token"
    assert SESSION_COOKIE not in response.cookies
    assert table_counts(db) == before
    assert _accounts(db) == [0, 0, 0]
    assert list(db.scalars(select(LoginAttempt.email))) == [auth_service.SETUP_THROTTLE_KEY]
    assert (await _setup(client, token)).status_code == 201


async def test_replayed_manifest_state_queues_no_second_conversion(
    client: AsyncClient, db: Session
) -> None:
    await _first_admin(client, db)
    state = await _start_manifest(client)
    assert (await _callback(client, state, secrets.token_urlsafe(20))).status_code == 202
    before = table_counts(db)
    registrations = _registrations(db)

    response = await _callback(client, state, secrets.token_urlsafe(20))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_manifest_state"
    assert table_counts(db) == before
    assert _registrations(db) == registrations
    assert _conversion_jobs(db) == 1


async def test_manifest_state_of_the_setup_session_is_refused_in_another_session(
    client: AsyncClient, db: Session
) -> None:
    await _first_admin(client, db)
    state = await _start_manifest(client)
    admin = db.scalars(select(WorkspaceMember)).one()
    client.cookies.clear()
    sign_in(client, db, admin.user_id, admin.workspace_id)
    before = table_counts(db)
    registrations = _registrations(db)

    response = await _callback(client, state, secrets.token_urlsafe(20))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_manifest_state"
    assert table_counts(db) == before
    assert _registrations(db) == registrations
    assert _conversion_jobs(db) == 0


async def test_refused_conversion_leaves_no_app_configured(
    client: AsyncClient, db: Session, app: FastAPI, gh: respx.Router
) -> None:
    await _first_admin(client, db)
    code = secrets.token_urlsafe(20)
    conversion = gh.post(f"/app-manifests/{code}/conversions").respond(404)
    state = await _start_manifest(client)
    assert (await _callback(client, state, code)).status_code == 202

    await _run_worker(db, app)

    assert conversion.call_count == 1
    assert _registrations(db) == [(GitHubAppRegistrationStatus.FAILED, "code_expired")]
    assert store.list_all(db) == []
    github_app = (await _status(client))["github_app"]
    assert github_app["configured"] is False
    assert github_app["source"] is None


async def test_changed_encryption_key_stops_api_and_worker_without_printing_anything(
    client: AsyncClient,
    db: Session,
    app: FastAPI,
    gh: respx.Router,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    converted = await _install_app(client, db, app, gh)
    right = app.state.env_settings
    assert instance_settings_service.check_key(db, right) > 0  # control: rows, and they read
    other = _key()
    restarted = build_app(secrets_encryption_key=other, github_app_id=None, ai_api_key=None)
    restarted.state.session_factory = lambda: nullcontext(db)
    capfd.readouterr()  # only what the two startups write counts, not the install above
    caplog.clear()

    with caplog.at_level(logging.DEBUG), capture_logs() as events:
        with pytest.raises(SecretsKeyError) as api_error:
            async with restarted.router.lifespan_context(restarted):
                pass
        with pytest.raises(SecretsKeyError) as worker_error:
            _check_instance_settings(restarted.state.session_factory, restarted.state.settings)
    streams = capfd.readouterr()
    written = streams.out + streams.err + caplog.text + repr(events)

    hidden = [
        right.secrets_encryption_key.get_secret_value(),
        other.get_secret_value(),
        str(converted["id"]),
        converted["slug"],
        converted["client_id"],
        converted["client_secret"],
        converted["webhook_secret"],
        converted["pem"].splitlines()[1],
    ]
    for caught in (api_error, worker_error):
        assert caught.value.reason == "wrong"
        printed = "".join(traceback.format_exception(caught.value)) + repr(caught.value)
        assert not [value for value in hidden if value in printed + written]
