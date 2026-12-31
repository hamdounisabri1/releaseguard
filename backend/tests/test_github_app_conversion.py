"""The ``github.convert_app_manifest`` job and the stored credentials it leaves (SCRUM-143)."""

import base64
import hmac
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_db
from app.core.config import Settings
from app.models import AuditLog
from app.models.integrations import (
    GitHubAppRegistration,
    GitHubAppRegistrationStatus,
    InstanceSettingName,
)
from app.repositories import instance_settings as store
from app.schemas.jobs import ConvertAppManifestPayload, JobKind
from app.services import instance_settings_service as service
from app.services.github_client import (
    AppCredentials,
    GitHubTransientError,
    convert_app_manifest,
)
from app.worker.__main__ import SettingsReloader
from app.worker.handlers.github_app_manifest import convert_manifest_spec
from app.worker.registry import build_registry
from app.worker.runner import ClaimedJob, JobContext, JobSpec, Worker, WorkerConfig
from tests.conftest import build_app, client_for
from tests.factories import make_user, make_workspace
from tests.snapshots import table_counts

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
KEY = base64.b64encode(b"K" * 32).decode()
CODE = "manifest-code-secret-value"
PEM = (
    "-----BEGIN RSA "
    + "PRIVATE KEY-----\nMIIfake-key-material\n-----END RSA "
    + "PRIVATE KEY-----\n"
)
CLIENT_SECRET = "client-secret-value-0001"  # noqa: S105
WEBHOOK_SECRET = "webhook-secret-value-0001"  # noqa: S105

BODY: dict[str, Any] = {
    "id": 424242,
    "slug": "releaseguard-acme",
    "client_id": "Iv1.0123456789abcdef",
    "client_secret": CLIENT_SECRET,
    "webhook_secret": WEBHOOK_SECRET,
    "pem": PEM,
}


def _settings(**values: Any) -> Settings:
    values.setdefault("secrets_encryption_key", SecretStr(KEY))
    return Settings(_env_file=None, env="local", site_origin="http://localhost:3000", **values)


class Github:
    """A fake ``api.github.com`` for the conversion call; records the requests it got."""

    def __init__(self, status: int = 201, body: Any = None) -> None:
        self.status = status
        self.body = BODY if body is None else body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.body, bytes):
            return httpx.Response(self.status, content=self.body)
        return httpx.Response(self.status, json=self.body)

    def convert(self) -> Any:
        return partial(
            convert_app_manifest,
            base_url="https://api.github.test",
            transport=httpx.MockTransport(self),
        )


def _registration(
    db: Session, *, status: GitHubAppRegistrationStatus = GitHubAppRegistrationStatus.CONVERTING
) -> GitHubAppRegistration:
    workspace = make_workspace(db)
    row = GitHubAppRegistration(
        workspace_id=workspace.id,
        requested_by_user_id=make_user(db).id,
        status=status.value,
        state_expires_at=NOW,
        code=CODE if status == GitHubAppRegistrationStatus.CONVERTING else None,
    )
    db.add(row)
    db.flush()
    return row


def _job(row: GitHubAppRegistration) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.CONVERT_GITHUB_APP_MANIFEST,
        workspace_id=row.workspace_id,
        payload=ConvertAppManifestPayload(registration_id=row.id).model_dump(mode="json"),
        attempt=1,
        max_attempts=3,
        created_at=None,
    )


async def _run(db: Session, spec: JobSpec, row: GitHubAppRegistration) -> None:
    await spec.handler(JobContext(job=_job(row), session=lambda: nullcontext(db), now=NOW))


def _fresh(db: Session, row: GitHubAppRegistration) -> GitHubAppRegistration:
    db.refresh(row)
    return row


def _stored_names(db: Session) -> set[str]:
    return {r.name for r in store.list_all(db)}


async def test_conversion_stores_the_credentials_encrypted_and_audits_without_secrets(
    db: Session,
) -> None:
    row = _registration(db)
    github = Github()
    settings = _settings()
    await _run(db, convert_manifest_spec(settings, github.convert()), row)

    assert len(github.requests) == 1
    request = github.requests[0]
    assert request.url.path == f"/app-manifests/{CODE}/conversions"
    assert "authorization" not in request.headers
    done = _fresh(db, row)
    assert done.status == GitHubAppRegistrationStatus.SUCCEEDED.value
    assert done.app_slug == "releaseguard-acme"
    assert done.code is None
    assert done.failure_reason is None
    # Six encrypted rows; no plaintext in the table.
    rows = {r.name: r for r in store.list_all(db)}
    assert set(rows) == {
        InstanceSettingName.GITHUB_APP_ID,
        InstanceSettingName.GITHUB_APP_SLUG,
        InstanceSettingName.GITHUB_APP_CLIENT_ID,
        InstanceSettingName.GITHUB_APP_CLIENT_SECRET,
        InstanceSettingName.GITHUB_APP_PRIVATE_KEY,
        InstanceSettingName.GITHUB_WEBHOOK_SECRET,
    }
    blob = b"".join(r.ciphertext for r in rows.values())
    for secret in (CLIENT_SECRET, WEBHOOK_SECRET, "fake-key-material"):
        assert secret.encode() not in blob
    # The store now yields a configured App.
    effective = service.effective_settings(db, settings)
    assert effective.github_app_id == 424242
    assert effective.github_app_slug == "releaseguard-acme"
    assert effective.github_app_private_key is not None
    assert effective.github_app_private_key.get_secret_value() == PEM
    assert effective.github_webhook_secret is not None
    assert effective.github_webhook_secret.get_secret_value() == WEBHOOK_SECRET
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "github_app.created")).one()
    assert audit.workspace_id == row.workspace_id
    assert audit.details_json == {"app_id": 424242, "slug": "releaseguard-acme"}
    dumped = repr(audit.details_json) + repr(audit.target_id)
    for secret in (CLIENT_SECRET, WEBHOOK_SECRET, CODE, "fake-key-material"):
        assert secret not in dumped


async def test_the_code_is_exchanged_at_the_configured_api_url(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GHES or a stub: the code goes where the manifest went, never to api.github.com.
    row = _registration(db)
    github = Github()
    seen: list[str] = []

    async def recording(code: str, *, base_url: str) -> Any:
        seen.append(base_url)
        return await convert_app_manifest(
            code, base_url=base_url, transport=httpx.MockTransport(github)
        )

    monkeypatch.setattr("app.worker.handlers.github_app_manifest.convert_app_manifest", recording)
    settings = _settings(github_api_url="https://ghes.example.test/api/v3")
    await _run(db, convert_manifest_spec(settings), row)

    assert seen == ["https://ghes.example.test/api/v3"]
    assert _fresh(db, row).status == GitHubAppRegistrationStatus.SUCCEEDED.value


async def test_a_null_webhook_secret_stores_five_rows(db: Session) -> None:
    row = _registration(db)
    github = Github(body={**BODY, "webhook_secret": None})
    await _run(db, convert_manifest_spec(_settings(), github.convert()), row)
    assert _fresh(db, row).status == GitHubAppRegistrationStatus.SUCCEEDED.value
    assert len(_stored_names(db)) == 5
    assert InstanceSettingName.GITHUB_WEBHOOK_SECRET not in _stored_names(db)


async def _deliver(db: Session, settings: Settings, secret: str) -> httpx.Response:
    """A ``workflow_run`` delivery signed with ``secret``, to an API running on ``settings``."""
    app = build_app()
    app.state.settings = settings
    app.dependency_overrides[get_db] = lambda: db
    payload = b'{"action": "completed"}'
    headers = {
        "X-GitHub-Event": "workflow_run",
        "X-GitHub-Delivery": str(uuid.uuid4()),
        "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), payload, sha256).hexdigest(),
    }
    async with client_for(app) as client:
        return await client.post("/api/v1/github/webhooks", content=payload, headers=headers)


async def test_an_app_without_a_webhook_secret_keeps_deliveries_refused(db: Session) -> None:
    # setup.sh writes a webhook secret to .env; a stored App must not fall back to it.
    leftover = "leftover-env-webhook-secret"
    settings = _settings(github_webhook_secret=SecretStr(leftover))
    row = _registration(db)
    github = Github(body={**BODY, "webhook_secret": None})
    await _run(db, convert_manifest_spec(settings, github.convert()), row)

    assert _fresh(db, row).status == GitHubAppRegistrationStatus.SUCCEEDED.value
    effective = service.effective_settings(db, settings)
    assert effective.github_app_id is not None
    assert effective.github_webhook_secret is None
    # Control: the same delivery passes the signature check while that secret is in force.
    assert (await _deliver(db, settings, leftover)).status_code != 401

    before = table_counts(db)
    refused = await _deliver(db, effective, leftover)

    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "invalid_signature"
    assert table_counts(db) == before


@pytest.mark.parametrize("status", [404, 422])
async def test_an_unknown_or_spent_code_fails_as_code_expired(db: Session, status: int) -> None:
    row = _registration(db)
    github = Github(status=status, body={"message": "Not Found"})
    await _run(db, convert_manifest_spec(_settings(), github.convert()), row)
    done = _fresh(db, row)
    assert done.status == GitHubAppRegistrationStatus.FAILED.value
    assert done.failure_reason == "code_expired"
    assert done.code is None
    assert _stored_names(db) == set()
    assert (
        db.scalars(select(AuditLog).where(AuditLog.action == "github_app.created")).first() is None
    )


@pytest.mark.parametrize(
    "body",
    [
        {**BODY, "client_secret": "   "},
        {**BODY, "pem": "not a pem"},
        {**BODY, "id": "424242"},
        {**BODY, "slug": "bad slug!"},
        ["not", "an", "object"],
    ],
)
async def test_a_malformed_answer_fails_as_conversion_failed_and_stores_nothing(
    db: Session, body: Any
) -> None:
    row = _registration(db)
    github = Github(body=body)
    await _run(db, convert_manifest_spec(_settings(), github.convert()), row)
    done = _fresh(db, row)
    assert done.status == GitHubAppRegistrationStatus.FAILED.value
    assert done.failure_reason == "conversion_failed"
    assert done.code is None
    assert _stored_names(db) == set()


async def test_invalid_json_fails_as_conversion_failed(db: Session) -> None:
    row = _registration(db)
    github = Github(status=201, body=b"<html>not json</html>")
    await _run(db, convert_manifest_spec(_settings(), github.convert()), row)
    assert _fresh(db, row).failure_reason == "conversion_failed"


async def test_a_server_error_is_retried_then_the_dead_job_closes_the_registration(
    db: Session,
) -> None:
    row = _registration(db)
    github = Github(status=500, body={"message": "boom"})
    spec = convert_manifest_spec(_settings(), github.convert())
    with pytest.raises(GitHubTransientError):
        await _run(db, spec, row)
    # Still converting, code kept for the retry.
    retry = _fresh(db, row)
    assert retry.status == GitHubAppRegistrationStatus.CONVERTING.value
    assert retry.code == CODE
    assert spec.on_dead is not None
    spec.on_dead(db, _job(row))
    dead = _fresh(db, row)
    assert dead.status == GitHubAppRegistrationStatus.FAILED.value
    assert dead.failure_reason == "conversion_failed"
    assert dead.code is None


async def test_a_network_error_is_transient_and_carries_no_detail(db: Session) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(GitHubTransientError) as error:
        await convert_app_manifest(
            CODE, base_url="https://api.github.test", transport=httpx.MockTransport(refuse)
        )
    assert CODE not in repr(error.value)
    assert error.value.__cause__ is None


async def test_without_an_encryption_key_it_fails_and_spends_no_code(db: Session) -> None:
    row = _registration(db)
    github = Github()
    settings = _settings(secrets_encryption_key=None)
    await _run(db, convert_manifest_spec(settings, github.convert()), row)
    assert github.requests == []
    done = _fresh(db, row)
    assert done.status == GitHubAppRegistrationStatus.FAILED.value
    assert done.failure_reason == "encryption_key_missing"
    assert done.code is None


async def test_an_app_configured_meanwhile_fails_and_spends_no_code(db: Session) -> None:
    row = _registration(db)
    github = Github()
    settings = _settings(github_app_id=777)
    await _run(db, convert_manifest_spec(settings, github.convert()), row)
    assert github.requests == []
    done = _fresh(db, row)
    assert done.failure_reason == "already_configured"
    assert done.code is None
    assert _stored_names(db) == set()


async def test_an_app_stored_during_the_call_is_not_overwritten(db: Session) -> None:
    row = _registration(db)
    settings = _settings()

    async def convert(code: str) -> AppCredentials:
        # Another process stored an App while GitHub was answering.
        service.put(db, settings, {InstanceSettingName.GITHUB_APP_ID: "999"})
        credentials: AppCredentials = await Github().convert()(code)
        return credentials

    await _run(db, convert_manifest_spec(settings, convert), row)
    assert _fresh(db, row).failure_reason == "already_configured"
    assert _stored_names(db) == {InstanceSettingName.GITHUB_APP_ID}


async def test_a_repeat_of_a_finished_job_writes_nothing(db: Session) -> None:
    row = _registration(db)
    github = Github()
    spec = convert_manifest_spec(_settings(), github.convert())
    await _run(db, spec, row)
    before = table_counts(db)
    stored = _stored_names(db)
    await _run(db, spec, row)
    assert len(github.requests) == 1  # the spent code is never sent again
    assert table_counts(db) == before
    assert _stored_names(db) == stored
    assert _fresh(db, row).status == GitHubAppRegistrationStatus.SUCCEEDED.value


async def test_a_dead_job_leaves_an_already_closed_registration_alone(db: Session) -> None:
    row = _registration(db)
    spec = convert_manifest_spec(_settings(), Github().convert())
    await _run(db, spec, row)
    assert spec.on_dead is not None
    spec.on_dead(db, _job(row))
    assert _fresh(db, row).status == GitHubAppRegistrationStatus.SUCCEEDED.value


def test_credentials_repr_shows_no_secret() -> None:
    text = repr(
        AppCredentials(
            id=1,
            slug="x",
            client_id="Iv1.abc",
            client_secret=CLIENT_SECRET,
            webhook_secret=WEBHOOK_SECRET,
            pem=PEM,
        )
    )
    for secret in (CLIENT_SECRET, WEBHOOK_SECRET, "MIIfake"):
        assert secret not in text


def test_the_conversion_job_is_registered_without_a_github_app() -> None:
    jobs = build_registry(_settings(), None)
    assert JobKind.CONVERT_GITHUB_APP_MANIFEST in jobs


async def test_the_worker_picks_up_a_stored_app_without_a_restart(db: Session) -> None:
    env = _settings()
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs=build_registry(env, None),
        config=WorkerConfig(),
    )
    reloader = SettingsReloader(
        worker,
        cast("sessionmaker[Session]", lambda: nullcontext(db)),
        env,
        None,
        service.fingerprint(db),
    )
    assert await reloader.reload_once() is False  # nothing changed
    before = worker.jobs
    assert JobKind.DISPATCH_DEPLOYMENT not in before

    row = _registration(db)
    await _run(db, convert_manifest_spec(env, Github().convert()), row)
    assert await reloader.reload_once() is True
    assert reloader.github is not None
    assert JobKind.DISPATCH_DEPLOYMENT in worker.jobs
    assert worker.jobs is not before
    assert await reloader.reload_once() is False  # the new state is remembered
    await reloader.aclose()
