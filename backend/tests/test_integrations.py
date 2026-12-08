"""GitHub integration connect, verify and disconnect (SCRUM-43): allowed, denied,
cross-workspace and refused-installation cases, plus the worker's verification job. The install
state and the ownership check (SCRUM-113): a callback needs this session's own unused state, and
the worker activates only an installation in the code's user's ``/user/installations``.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, Integration, Job, UserSession, Workspace
from app.models.enums import IntegrationStatus, JobStatus
from app.repositories import integrations as integration_repository
from app.schemas.jobs import JobKind
from app.services.integration_service import InstallationInfo, VerificationRefused
from app.worker.handlers.github_installation import verify_installation_spec
from app.worker.runner import Worker, WorkerConfig
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_integration, make_workspace, make_workspace_user

ORIGIN = {"Origin": SITE_ORIGIN}
BASE = "/api/v1/integrations"
CALLBACK = f"{BASE}/github/callback"
INSTALL_STATE = f"{BASE}/github/install-state"
SLUG = "releaseguard-dev"
CODE = "oauth-code-1"


@pytest.fixture(autouse=True)
def _app_configured(db_app: FastAPI) -> None:
    db_app.state.settings = db_app.state.settings.model_copy(
        update={
            "github_app_slug": SLUG,
            "github_app_client_id": "Iv23liTestClient",
            "github_app_client_secret": SecretStr("test-client-secret"),
        }
    )


def _as(
    client: AsyncClient, db: Session, role: Role, workspace: Workspace | None = None
) -> Workspace:
    workspace = workspace or make_workspace(db)
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return workspace


def _installation_id() -> int:
    return uuid.uuid4().int % 10**9 + 1


def _audit_actions(db: Session, target_id: uuid.UUID) -> list[str]:
    return list(
        db.scalars(
            select(AuditLog.action)
            .where(AuditLog.target_id == target_id)
            .order_by(AuditLog.created_at, AuditLog.action)
        ).all()
    )


def _verify_jobs(db: Session, workspace: Workspace) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.workspace_id == workspace.id,
                Job.kind == JobKind.VERIFY_GITHUB_INSTALLATION.value,
            )
        ).all()
    )


async def _state(client: AsyncClient) -> str:
    """Start Connect as the signed-in Admin; the state GitHub would echo back."""
    response = await client.post(INSTALL_STATE, headers=ORIGIN)
    assert response.status_code == 201, response.text
    url: str = response.json()["url"]
    return parse_qs(urlsplit(url).query)["state"][0]


async def _callback(
    client: AsyncClient, installation_id: int, *, state: str | None = None, **extra: object
) -> dict[str, object]:
    """A callback body as GitHub's redirect would carry it, with a fresh state by default."""
    return {
        "installation_id": installation_id,
        "code": CODE,
        "state": state if state is not None else await _state(client),
        **extra,
    }


def _counts(db: Session) -> tuple[int, int, int]:
    return (
        db.scalar(select(func.count()).select_from(Integration)) or 0,
        db.scalar(select(func.count()).select_from(Job)) or 0,
        db.scalar(select(func.count()).select_from(AuditLog)) or 0,
    )


# --- Connect --------------------------------------------------------------------------------


async def test_admin_links_an_installation_as_pending_and_enqueues_verification(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    installation_id = _installation_id()

    response = await db_client.post(
        CALLBACK,
        json=await _callback(db_client, installation_id, setup_action="install"),
        headers=ORIGIN,
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "pending"
    assert body["installation_id"] == installation_id
    assert body["account_login"] is None
    assert "oauth_code" not in body and CODE not in response.text  # never returned
    integration = db.get(Integration, uuid.UUID(body["id"]))
    assert integration is not None and integration.oauth_code == CODE
    jobs = _verify_jobs(db, workspace)
    assert len(jobs) == 1
    assert jobs[0].payload == {"integration_id": body["id"]}
    assert _audit_actions(db, uuid.UUID(body["id"])) == ["integration.requested"]
    # Not usable for dispatches until the worker verifies it.
    assert integration_repository.get_active_github(db, workspace.id) is None


async def test_the_same_installation_again_returns_the_existing_link(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    installation_id = _installation_id()
    first = await db_client.post(
        CALLBACK, json=await _callback(db_client, installation_id), headers=ORIGIN
    )

    again = await db_client.post(
        CALLBACK,
        json=await _callback(db_client, installation_id, setup_action="update"),
        headers=ORIGIN,
    )

    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert len(_verify_jobs(db, workspace)) == 1


async def test_an_installation_linked_to_another_workspace_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    owner = make_workspace(db)
    taken = make_integration(db, owner, status=IntegrationStatus.ACTIVE)
    _as(db_client, db, Role.ADMIN)
    body = await _callback(db_client, taken.installation_id)
    before = _counts(db)

    response = await db_client.post(CALLBACK, json=body, headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "installation_unavailable"
    assert str(owner.id) not in response.text
    assert _counts(db) == before  # nothing written: no integration, job or audit row


async def test_a_disconnected_installation_can_be_linked_again(
    db_client: AsyncClient, db: Session
) -> None:
    old = make_integration(db, make_workspace(db), status=IntegrationStatus.DISCONNECTED)
    _as(db_client, db, Role.ADMIN)

    response = await db_client.post(
        CALLBACK, json=await _callback(db_client, old.installation_id), headers=ORIGIN
    )

    assert response.status_code == 202


async def test_a_second_installation_in_one_workspace_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    make_integration(db, workspace, status=IntegrationStatus.ACTIVE)
    body = await _callback(db_client, _installation_id())
    before = _counts(db)

    response = await db_client.post(CALLBACK, json=body, headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "integration_exists"
    assert _counts(db) == before


@pytest.mark.parametrize(
    "body",
    [
        {"installation_id": 0},
        {"installation_id": -5},
        {"installation_id": "12; DROP TABLE"},
        {"installation_id": 2**63},
        {"setup_action": "delete"},
        {"workspace_id": str(uuid.uuid4())},
        {"code": None},  # GitHub's redirect without an OAuth code (OAuth during install off)
        {"code": ""},
        {"code": "a b"},
        {"code": "x" * 256},
        {"state": None},  # missing state
        {"state": "short"},
        {"state": "../" * 10},
    ],
)
async def test_a_malformed_callback_is_422_and_writes_nothing(
    db_client: AsyncClient, db: Session, body: dict[str, object]
) -> None:
    _as(db_client, db, Role.ADMIN)
    full = await _callback(db_client, 1)
    sent = {k: v for k, v in (full | body).items() if v is not None}
    before = _counts(db)

    response = await db_client.post(CALLBACK, json=sent, headers=ORIGIN)

    assert response.status_code == 422
    assert _counts(db) == before


async def test_an_empty_callback_is_422(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)

    assert (await db_client.post(CALLBACK, json={}, headers=ORIGIN)).status_code == 422


# --- The install state (SCRUM-113) ------------------------------------------------------------


def _refused(response_status: int, body: dict[str, Any]) -> bool:
    return response_status == 403 and body["error"]["code"] == "invalid_install_state"


async def test_connect_returns_the_install_link_with_a_state(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)

    response = await db_client.post(INSTALL_STATE, headers=ORIGIN)

    assert response.status_code == 201, response.text
    url = urlsplit(response.json()["url"])
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "github.com",
        f"/apps/{SLUG}/installations/new",
    )
    state = parse_qs(url.query)["state"][0]
    assert len(state) >= 40
    expires_at = datetime.fromisoformat(response.json()["expires_at"])
    assert timedelta(minutes=9) < expires_at - datetime.now(UTC) <= timedelta(minutes=10)
    # Only its hash is stored, on the Admin's session.
    stored = db.scalars(select(UserSession.github_install_state_hash)).all()
    assert state.encode() not in [h for h in stored if h]


async def test_a_state_from_another_session_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    # The attacker starts Connect in their own session, then gets an Admin to post it.
    workspace = _as(db_client, db, Role.ADMIN)
    attackers_state = await _state(db_client)
    _as(db_client, db, Role.ADMIN, workspace)  # another Admin of the same workspace
    before = _counts(db)

    response = await db_client.post(
        CALLBACK, json=await _callback(db_client, 1, state=attackers_state), headers=ORIGIN
    )

    assert _refused(response.status_code, response.json())
    assert _counts(db) == before


async def test_a_state_from_another_workspace_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    foreign_state = await _state(db_client)
    _as(db_client, db, Role.ADMIN)  # an Admin of another workspace
    before = _counts(db)

    response = await db_client.post(
        CALLBACK, json=await _callback(db_client, 1, state=foreign_state), headers=ORIGIN
    )

    assert _refused(response.status_code, response.json())
    assert _counts(db) == before


async def test_a_replayed_state_is_refused(db_client: AsyncClient, db: Session) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    body = await _callback(db_client, _installation_id())
    first = await db_client.post(CALLBACK, json=body, headers=ORIGIN)
    assert first.status_code == 202
    await db_client.delete(f"{BASE}/{first.json()['id']}", headers=ORIGIN)
    before = _counts(db)

    replay = await db_client.post(CALLBACK, json=body, headers=ORIGIN)

    assert _refused(replay.status_code, replay.json())
    assert _counts(db) == before
    assert len(_verify_jobs(db, workspace)) == 1


async def test_a_made_up_or_superseded_state_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    older = await _state(db_client)
    await _state(db_client)  # a second Connect replaces the first
    before = _counts(db)

    for state in (older, "A" * 43):
        response = await db_client.post(
            CALLBACK, json=await _callback(db_client, 1, state=state), headers=ORIGIN
        )
        assert _refused(response.status_code, response.json())
    assert _counts(db) == before


async def test_an_expired_state_is_refused(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)
    state = await _state(db_client)
    db.execute(
        update(UserSession).values(
            github_install_state_expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    before = _counts(db)

    response = await db_client.post(
        CALLBACK, json=await _callback(db_client, 1, state=state), headers=ORIGIN
    )

    assert _refused(response.status_code, response.json())
    assert _counts(db) == before


@pytest.mark.parametrize(
    "unset", ["github_app_slug", "github_app_client_id", "github_app_client_secret"]
)
async def test_connect_needs_the_slug_and_the_oauth_client(
    db_app: FastAPI, db_client: AsyncClient, db: Session, unset: str
) -> None:
    # Without the OAuth client the code would expire while its check waits in pending.
    settings = db_app.state.settings
    kept = {
        name: getattr(settings, name)
        for name in ("github_app_slug", "github_app_client_id", "github_app_client_secret")
        if name != unset
    }
    db_app.state.settings = settings.model_copy(update={unset: None})
    _as(db_client, db, Role.ADMIN)
    before = _counts(db)

    response = await db_client.post(INSTALL_STATE, headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "github_app_not_configured"
    # SCRUM-138: the 409 names exactly the unset setting, so a stale container is obvious, and
    # never echoes a configured value.
    assert error["details"] == {"missing": [unset.upper()]}
    assert unset.upper() in error["message"]
    assert "recreate both containers" in error["message"]
    for value in kept.values():
        plain = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        assert str(plain) not in response.text
    assert _counts(db) == before
    assert not any(db.scalars(select(UserSession.github_install_state_hash)).all())


async def test_connect_names_every_missing_setting_in_order(
    db_app: FastAPI, db_client: AsyncClient, db: Session
) -> None:
    db_app.state.settings = db_app.state.settings.model_copy(
        update={"github_app_client_id": None, "github_app_client_secret": None}
    )
    _as(db_client, db, Role.ADMIN)

    response = await db_client.post(INSTALL_STATE, headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["details"] == {"missing": ["GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET"]}
    assert "GITHUB_APP_CLIENT_ID, GITHUB_APP_CLIENT_SECRET are empty" in error["message"]


async def test_connect_is_audited_without_the_state(db_client: AsyncClient, db: Session) -> None:
    workspace = _as(db_client, db, Role.ADMIN)

    state = await _state(db_client)

    row = db.scalars(select(AuditLog).where(AuditLog.action == "integration.install_started")).one()
    assert row.target_id == workspace.id
    assert state not in str(row.details_json)


async def test_a_state_is_used_up_even_when_the_link_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    taken = make_integration(db, make_workspace(db), status=IntegrationStatus.ACTIVE)
    _as(db_client, db, Role.ADMIN)
    body = await _callback(db_client, taken.installation_id)
    refused = await db_client.post(CALLBACK, json=body, headers=ORIGIN)
    assert refused.status_code == 409

    retry = await db_client.post(
        CALLBACK, json=body | {"installation_id": _installation_id()}, headers=ORIGIN
    )

    assert _refused(retry.status_code, retry.json())


async def test_connecting_a_pending_installation_again_keeps_the_newest_code(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    installation_id = _installation_id()
    first = await db_client.post(
        CALLBACK, json=await _callback(db_client, installation_id), headers=ORIGIN
    )

    again = await db_client.post(
        CALLBACK,
        json=await _callback(db_client, installation_id) | {"code": "fresh-code"},
        headers=ORIGIN,
    )

    assert again.status_code == 200
    assert _integration(db, uuid.UUID(first.json()["id"])).oauth_code == "fresh-code"
    assert len(_verify_jobs(db, workspace)) == 1


def test_an_oauth_code_can_only_sit_on_a_pending_link(db: Session) -> None:
    integration = make_integration(db, make_workspace(db), status=IntegrationStatus.ACTIVE)
    integration.oauth_code = CODE
    with pytest.raises(IntegrityError, match="ck_integrations_oauth_code_pending"):
        db.flush()
    db.rollback()


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_can_connect_list_or_disconnect(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = _as(db_client, db, role)
    integration = make_integration(db, workspace)
    before = _counts(db)

    start = await db_client.post(INSTALL_STATE, headers=ORIGIN)
    connect = await db_client.post(
        CALLBACK,
        json={"installation_id": _installation_id(), "code": CODE, "state": "S" * 43},
        headers=ORIGIN,
    )
    listing = await db_client.get(BASE)
    remove = await db_client.delete(f"{BASE}/{integration.id}", headers=ORIGIN)

    assert (start.status_code, connect.status_code, listing.status_code, remove.status_code) == (
        403,
        403,
        403,
        403,
    )
    assert connect.json()["error"]["code"] == "forbidden"  # the role check comes first
    assert _counts(db) == before
    db.refresh(integration)
    assert integration.status == IntegrationStatus.ACTIVE.value


# --- List and disconnect --------------------------------------------------------------------


async def test_admin_lists_only_their_workspaces_integrations(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    own = make_integration(db, workspace, status=IntegrationStatus.DISCONNECTED)
    make_integration(db, make_workspace(db))

    response = await db_client.get(BASE)

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(own.id)]


async def test_disconnect_stops_dispatches_and_is_audited(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    integration = make_integration(db, workspace, status=IntegrationStatus.ACTIVE)
    assert integration_repository.get_active_github(db, workspace.id) is not None

    response = await db_client.delete(f"{BASE}/{integration.id}", headers=ORIGIN)
    again = await db_client.delete(f"{BASE}/{integration.id}", headers=ORIGIN)

    assert (response.status_code, again.status_code) == (204, 204)
    assert integration_repository.get_active_github(db, workspace.id) is None
    db.refresh(integration)
    assert integration.status == IntegrationStatus.DISCONNECTED.value
    assert integration.disconnected_at is not None
    assert _audit_actions(db, integration.id) == ["integration.disconnected"]  # once


async def test_another_workspaces_integration_is_404_and_untouched(
    db_client: AsyncClient, db: Session
) -> None:
    foreign = make_integration(db, make_workspace(db))
    _as(db_client, db, Role.ADMIN)

    response = await db_client.delete(f"{BASE}/{foreign.id}", headers=ORIGIN)

    assert response.status_code == 404
    db.refresh(foreign)
    assert foreign.status == IntegrationStatus.ACTIVE.value


# --- The worker's verification job ----------------------------------------------------------


class FakeGitHub:
    """``InstallationLookup``: the installations each OAuth code's user can access."""

    def __init__(
        self,
        users: dict[str, dict[int, InstallationInfo]],
        *,
        down: bool = False,
    ) -> None:
        self.users = users
        self.down = down
        self.calls: list[tuple[str, int]] = []

    async def verify_user_installation(
        self, code: str, installation_id: int
    ) -> InstallationInfo | VerificationRefused:
        self.calls.append((code, installation_id))
        if self.down:
            raise ConnectionError("api.github.com unreachable")
        if code not in self.users:
            return VerificationRefused.CODE_EXCHANGE_FAILED
        info = self.users[code].get(installation_id)
        return info if info is not None else VerificationRefused.NOT_IN_USER_INSTALLATIONS


INFO = InstallationInfo(
    account_login="octo-org", permissions={"actions": "write", "contents": "read"}
)


def _verifier(db: Session, github: FakeGitHub) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.VERIFY_GITHUB_INSTALLATION.value: verify_installation_spec(github)},
        config=WorkerConfig(backoff_base_seconds=1),
        clock=lambda: datetime.now(UTC) + timedelta(hours=1),
    )


async def _connect(client: AsyncClient, db: Session) -> tuple[Workspace, uuid.UUID, int]:
    workspace = _as(client, db, Role.ADMIN)
    installation_id = _installation_id()
    response = await client.post(
        CALLBACK, json=await _callback(client, installation_id), headers=ORIGIN
    )
    assert response.status_code == 202
    return workspace, uuid.UUID(response.json()["id"]), installation_id


def _integration(db: Session, integration_id: uuid.UUID) -> Integration:
    integration = db.get(Integration, integration_id)
    assert integration is not None
    db.refresh(integration)
    return integration


def _failure_reason(db: Session, integration_id: uuid.UUID) -> str:
    row = db.scalars(
        select(AuditLog).where(
            AuditLog.target_id == integration_id,
            AuditLog.action == "integration.verification_failed",
        )
    ).one()
    return str(row.details_json["reason"])


async def test_an_installation_the_admin_can_access_becomes_active(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, integration_id, installation_id = await _connect(db_client, db)
    github = FakeGitHub({CODE: {installation_id: INFO}})

    assert await _verifier(db, github).run_once() == 1

    assert github.calls == [(CODE, installation_id)]
    active = integration_repository.get_active_github(db, workspace.id)
    assert active is not None and active.id == integration_id
    assert active.account_login == "octo-org"
    assert active.permissions_summary == {"actions": "write", "contents": "read"}
    assert active.connected_at is not None
    assert active.oauth_code is None  # used once, then gone
    # In write order: record_audit stamps clock_timestamp(), even inside one test transaction.
    assert _audit_actions(db, integration_id) == ["integration.requested", "integration.connected"]
    listing = await db_client.get(BASE)
    assert listing.json()[0]["status"] == "active"


async def test_someone_elses_installation_is_refused(db_client: AsyncClient, db: Session) -> None:
    # The installation exists for our App, but the Admin's GitHub user can't access it.
    workspace, integration_id, installation_id = await _connect(db_client, db)
    github = FakeGitHub({CODE: {installation_id + 1: INFO}})

    await _verifier(db, github).run_once()

    assert integration_repository.get_active_github(db, workspace.id) is None
    integration = _integration(db, integration_id)
    assert integration.status == IntegrationStatus.INVALID.value
    assert integration.oauth_code is None
    assert integration.account_login is None  # nothing learned about it is kept
    assert _failure_reason(db, integration_id) == "not_in_user_installations"


async def test_a_failed_code_exchange_marks_the_link_invalid(
    db_client: AsyncClient, db: Session
) -> None:
    _workspace, integration_id, _ = await _connect(db_client, db)
    github = FakeGitHub({})  # GitHub refuses the code

    await _verifier(db, github).run_once()

    integration = _integration(db, integration_id)
    assert integration.status == IntegrationStatus.INVALID.value
    assert integration.oauth_code is None
    assert _failure_reason(db, integration_id) == "code_exchange_failed"


async def test_a_pending_link_without_a_code_is_never_activated(
    db_client: AsyncClient, db: Session
) -> None:
    # Linked before the ownership check existed: nothing proves who installed it.
    _workspace, integration_id, installation_id = await _connect(db_client, db)
    integration = _integration(db, integration_id)
    integration.oauth_code = None
    db.commit()
    github = FakeGitHub({CODE: {installation_id: INFO}})

    await _verifier(db, github).run_once()

    assert github.calls == []
    assert _integration(db, integration_id).status == IntegrationStatus.INVALID.value
    assert _failure_reason(db, integration_id) == "no_user_authorization"


async def test_a_link_disconnected_before_verification_stays_disconnected(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, integration_id, installation_id = await _connect(db_client, db)
    await db_client.delete(f"{BASE}/{integration_id}", headers=ORIGIN)
    assert _integration(db, integration_id).oauth_code is None  # cleared on disconnect
    github = FakeGitHub({CODE: {installation_id: INFO}})

    await _verifier(db, github).run_once()

    assert github.calls == []  # nothing left to verify
    assert integration_repository.get_active_github(db, workspace.id) is None


async def test_github_unreachable_retries_then_marks_the_link_invalid(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, integration_id, _ = await _connect(db_client, db)
    github = FakeGitHub({}, down=True)
    job = _verify_jobs(db, workspace)[0]
    job.max_attempts = 2
    db.commit()
    clock = [datetime.now(UTC) + timedelta(hours=1)]
    worker = _verifier(db, github)
    worker.clock = lambda: clock[0]

    await worker.run_once()  # attempt 1: retried
    db.refresh(job)
    assert job.status == JobStatus.PENDING.value
    clock[0] += timedelta(minutes=5)
    await worker.run_once()  # attempt 2: dead → on_dead marks it invalid

    db.refresh(job)
    assert job.status == JobStatus.DEAD.value
    integration = _integration(db, integration_id)
    assert integration.status == IntegrationStatus.INVALID.value
    assert integration.oauth_code is None
    assert _failure_reason(db, integration_id) == "github_unreachable"
    assert CODE not in str(job.payload) and CODE not in str(job.last_error)


# --- Install URL for the Settings page (SCRUM-50) ---

INSTALL_URL = f"{BASE}/github/install-url"


@pytest.mark.parametrize(
    ("slug", "expected"),
    [
        (None, None),
        ("releaseguard-dev", "https://github.com/apps/releaseguard-dev/installations/new"),
    ],
)
async def test_the_admin_gets_the_apps_install_url(
    db_app: FastAPI, db_client: AsyncClient, db: Session, slug: str | None, expected: str | None
) -> None:
    # Without a state: this only tells the page whether Connect is available.
    db_app.state.settings = db_app.state.settings.model_copy(update={"github_app_slug": slug})
    _as(db_client, db, Role.ADMIN)

    response = await db_client.get(INSTALL_URL)

    assert response.status_code == 200, response.text
    assert response.json() == {"url": expected}


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_gets_the_install_url(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    _as(db_client, db, role)

    response = await db_client.get(INSTALL_URL)

    assert response.status_code == 403
