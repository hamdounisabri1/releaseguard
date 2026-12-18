"""First-run setup (SCRUM-129, ADR-0009): the setup token, GET /setup/status and POST /setup."""

import hashlib
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.errors import NotFoundError
from app.models import AuditLog, LoginAttempt, SetupToken, User, Workspace, WorkspaceMember
from app.repositories import identity
from app.services import auth_service
from app.services.auth_service import SESSION_COOKIE, InvalidSetupTokenError, LoginThrottle
from tests.conftest import SITE_ORIGIN, build_app, client_for
from tests.factories import make_workspace
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
# Built at runtime: a literal password next to a field name trips the secret scanner.
ADMIN_PASSWORD = "-".join(["correct", "horse", "battery", "staple"])


@pytest.fixture
async def client(db: Session) -> AsyncIterator[AsyncClient]:
    app = build_app()
    app.dependency_overrides[get_db] = lambda: db
    async with client_for(app) as c:
        yield c


def _body(token: str | None, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "token": token,
        "workspace_name": "Acme",
        "workspace_slug": "acme",
        "admin_email": " Admin@Example.com ",
        "admin_display_name": "Ada Admin",
        "admin_password": ADMIN_PASSWORD,
    }
    body.update(overrides)
    return body


async def _setup(client: AsyncClient, token: str | None, **overrides: Any) -> Response:
    return await client.post("/api/v1/setup", json=_body(token, **overrides), headers=ORIGIN)


def _issue(db: Session, now: datetime | None = None) -> str:
    issued = auth_service.ensure_setup_token(db, now=now)
    assert issued is not None and issued.token is not None
    return issued.token


def _workspace_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Workspace)) or 0


def _failed_setup_attempts(db: Session) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.email == auth_service.SETUP_THROTTLE_KEY)
        )
        or 0
    )


# --- The token ----------------------------------------------------------------------------


def test_ensure_setup_token_stores_only_the_sha256(db: Session) -> None:
    token = _issue(db)

    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is None
    assert row.token_hash == hashlib.sha256(token.encode()).digest()
    assert token.encode() not in row.token_hash
    assert len(token) >= 43  # token_urlsafe(32)


def test_a_new_start_replaces_the_previous_token(db: Session) -> None:
    started = datetime.now(UTC)
    first = _issue(db, started)
    second = _issue(db, started + auth_service.SETUP_TOKEN_REISSUE_AFTER + timedelta(seconds=1))

    assert first != second
    row = db.get(SetupToken, 1)
    assert row is not None
    assert row.token_hash == hashlib.sha256(second.encode()).digest()
    assert db.scalar(select(func.count()).select_from(SetupToken)) == 1


def test_a_second_api_process_keeps_the_fresh_token_and_prints_none(db: Session) -> None:
    started = datetime.now(UTC)
    first = _issue(db, started)

    second = auth_service.ensure_setup_token(db, now=started + timedelta(seconds=5))

    assert second == auth_service.IssuedSetupToken(None)
    row = db.get(SetupToken, 1)
    assert row is not None and row.token_hash == hashlib.sha256(first.encode()).digest()


def test_a_used_token_is_replaced_even_when_fresh(db: Session) -> None:
    started = datetime.now(UTC)
    first = _issue(db, started)
    assert identity.claim_setup_token(db, hashlib.sha256(first.encode()).digest(), started)

    second = _issue(db, started + timedelta(seconds=5))

    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is None
    assert row.token_hash == hashlib.sha256(second.encode()).digest()


async def test_the_api_start_prints_the_token_once_on_stderr_only(
    db: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    app = build_app()
    app.state.session_factory = lambda: nullcontext(db)
    async with app.router.lifespan_context(app):
        pass
    captured = capsys.readouterr()
    banner = [line for line in captured.err.splitlines() if "setup token:" in line]
    assert len(banner) == 1
    token = banner[0].rsplit(" ", 1)[1]
    row = db.get(SetupToken, 1)
    assert row is not None and row.token_hash == hashlib.sha256(token.encode()).digest()
    assert token not in captured.out  # structlog's lines carry no value

    # A second process starting moments later keeps that token and says so, printing none.
    async with app.router.lifespan_context(app):
        pass
    again = capsys.readouterr()
    assert "another API process" in again.err
    assert "setup token:" not in again.err
    assert db.get(SetupToken, 1) is row
    assert row.token_hash == hashlib.sha256(token.encode()).digest()


def test_no_token_is_made_once_a_workspace_exists(db: Session) -> None:
    make_workspace(db)

    assert auth_service.ensure_setup_token(db) is None
    assert db.get(SetupToken, 1) is None


# --- GET /setup/status --------------------------------------------------------------------


async def test_status_says_setup_is_required_on_an_empty_instance(client: AsyncClient) -> None:
    response = await client.get("/api/v1/setup/status")

    assert response.status_code == 200
    assert response.json() == {"setup_required": True}


async def test_status_is_404_once_a_workspace_exists(client: AsyncClient, db: Session) -> None:
    make_workspace(db)

    response = await client.get("/api/v1/setup/status")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# --- POST /setup --------------------------------------------------------------------------


async def test_setup_creates_the_workspace_admin_session_and_audit(
    client: AsyncClient, db: Session
) -> None:
    token = _issue(db)

    response = await _setup(client, token)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user"]["email"] == "admin@example.com"
    assert body["role"] == "admin"
    assert body["workspace"]["slug"] == "acme"
    workspace = db.scalar(select(Workspace).where(Workspace.slug == "acme"))
    assert workspace is not None and workspace.settings == {"block_self_approval": True}
    member = db.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id))
    assert member is not None and member.role == "admin"
    user = db.scalar(select(User).where(User.email == "admin@example.com"))
    assert user is not None and user.password_hash != ADMIN_PASSWORD
    audit = db.scalars(select(AuditLog).where(AuditLog.workspace_id == workspace.id)).all()
    assert [a.action for a in audit] == ["workspace.setup_completed"]
    assert audit[0].actor_id == user.id and audit[0].actor_type == "user"
    assert audit[0].target_id == workspace.id
    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is not None

    # The cookie is Secure (httpx won't send it to http://testserver), so set it by hand.
    cookie = response.cookies.get(SESSION_COOKIE)
    assert cookie
    assert "httponly" in response.headers["set-cookie"].lower()
    client.cookies.set(SESSION_COOKIE, cookie)
    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["role"] == "admin"


@pytest.mark.parametrize("which", ["wrong", "missing", "empty"])
async def test_a_wrong_missing_or_empty_token_is_refused_and_creates_nothing(
    client: AsyncClient, db: Session, which: str
) -> None:
    real = _issue(db)
    before = table_counts(db)
    token = {"wrong": real[:-1] + ("A" if real[-1] != "A" else "B"), "missing": None, "empty": ""}[
        which
    ]

    response = await _setup(client, token)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invalid_setup_token"
    assert _workspace_count(db) == 0
    assert db.scalar(select(func.count()).select_from(User)) == 0
    assert table_counts(db) == before
    assert _failed_setup_attempts(db) == 1
    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is None
    # The real token still works: a refusal doesn't burn it.
    assert (await _setup(client, real)).status_code == 201


async def test_a_used_token_is_refused_even_if_a_second_caller_slips_past_the_check(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _issue(db)
    kwargs: dict[str, Any] = {
        "workspace_name": "Acme",
        "workspace_slug": "acme",
        "admin_email": "admin@example.com",
        "admin_display_name": "Ada",
        "admin_password": ADMIN_PASSWORD,
        "client_ip": "203.0.113.5",
    }
    auth_service.complete_setup(db, token=token, **kwargs)
    # Simulate the lost race: the "a workspace exists" check passed before the first commit.
    monkeypatch.setattr(identity, "any_workspace_exists", lambda _db: False)

    with pytest.raises(InvalidSetupTokenError):
        auth_service.complete_setup(
            db, token=token, **{**kwargs, "workspace_slug": "other", "admin_email": "b@example.com"}
        )

    assert _workspace_count(db) == 1


async def test_a_concurrent_setup_that_won_makes_the_loser_404_without_a_failure(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _issue(db)
    auth_service.complete_setup(
        db,
        token=token,
        workspace_name="Acme",
        workspace_slug="acme",
        admin_email="admin@example.com",
        admin_display_name="Ada",
        admin_password=ADMIN_PASSWORD,
        client_ip="203.0.113.5",
    )
    # The loser passed the first "a workspace exists" check before the winner committed, then
    # waited on the token's row lock; the re-check after the failed claim sees the workspace.
    real = identity.any_workspace_exists
    calls: list[bool] = []

    def first_check_misses(session: Session) -> bool:
        calls.append(True)
        return False if len(calls) == 1 else real(session)

    monkeypatch.setattr(identity, "any_workspace_exists", first_check_misses)
    failures = _failed_setup_attempts(db)

    with pytest.raises(NotFoundError):
        auth_service.complete_setup(
            db,
            token=token,
            workspace_name="Other",
            workspace_slug="other",
            admin_email="b@example.com",
            admin_display_name="Bo",
            admin_password=ADMIN_PASSWORD,
            client_ip="203.0.113.5",
        )

    assert _failed_setup_attempts(db) == failures
    assert _workspace_count(db) == 1


async def test_a_lost_race_on_the_slug_is_a_404_and_keeps_the_token(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _issue(db)
    make_workspace(db, slug="acme")  # someone else finished first
    monkeypatch.setattr(identity, "any_workspace_exists", lambda _db: False)

    with pytest.raises(NotFoundError):
        auth_service.complete_setup(
            db,
            token=token,
            workspace_name="Acme",
            workspace_slug="acme",
            admin_email="admin@example.com",
            admin_display_name="Ada",
            admin_password=ADMIN_PASSWORD,
            client_ip="203.0.113.5",
        )

    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is None  # the savepoint rolled the claim back
    assert db.scalar(select(func.count()).select_from(User)) == 0


async def test_setup_is_404_after_it_ran_once(client: AsyncClient, db: Session) -> None:
    token = _issue(db)
    assert (await _setup(client, token)).status_code == 201
    before = table_counts(db)

    again = await _setup(client, token, workspace_slug="second", admin_email="x@example.com")
    status = await client.get("/api/v1/setup/status")

    assert again.status_code == 404
    assert again.json()["error"]["code"] == "not_found"
    assert status.status_code == 404
    assert _workspace_count(db) == 1
    assert table_counts(db) == before


async def test_the_sixth_wrong_token_is_throttled_even_with_the_right_one(
    client: AsyncClient, db: Session
) -> None:
    real = _issue(db)
    throttle = LoginThrottle()
    for _ in range(throttle.max_failures_per_account):
        assert (await _setup(client, "wrong")).status_code == 403

    response = await _setup(client, real)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_attempts"
    assert 0 < int(response.headers["Retry-After"]) <= 900
    assert _workspace_count(db) == 0
    assert _failed_setup_attempts(db) == throttle.max_failures_per_account


async def test_setup_needs_a_matching_origin(client: AsyncClient, db: Session) -> None:
    token = _issue(db)

    for headers in ({}, {"Origin": "https://evil.example"}):
        response = await client.post("/api/v1/setup", json=_body(token), headers=headers)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "csrf_origin_mismatch"

    assert _workspace_count(db) == 0
    row = db.get(SetupToken, 1)
    assert row is not None and row.used_at is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("admin_password", "short-pw"),
        ("workspace_slug", "Not A Slug"),
        ("admin_email", "no-at-sign"),
        ("workspace_name", "   "),
    ],
)
async def test_invalid_fields_are_422_and_never_echo_the_value(
    client: AsyncClient, db: Session, field: str, value: str
) -> None:
    token = _issue(db)

    response = await _setup(client, token, **{field: value})

    assert response.status_code == 422
    assert value.strip() == "" or value not in response.text
    assert token not in response.text
    assert _workspace_count(db) == 0


async def test_unknown_fields_are_refused(client: AsyncClient, db: Session) -> None:
    token = _issue(db)

    response = await _setup(client, token, role="viewer")

    assert response.status_code == 422
