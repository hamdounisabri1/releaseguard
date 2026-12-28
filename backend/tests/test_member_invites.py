"""Invite links: ``POST /workspace/members`` and the public ``POST /invites/accept``
(SCRUM-150).
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import ForbiddenError
from app.core.permissions import Role
from app.models import AuditLog, MemberInvite, User, Workspace, WorkspaceMember
from app.repositories import identity
from app.services import member_service
from app.services.auth_service import Principal
from tests.conftest import SITE_ORIGIN, client_for, sign_in
from tests.factories import (
    DEFAULT_PASSWORD,
    make_member,
    make_user,
    make_workspace,
    make_workspace_user,
)

ORIGIN = {"Origin": SITE_ORIGIN}
MEMBERS = "/api/v1/workspace/members"
ACCEPT = "/api/v1/invites/accept"
PASSWORD = "a brand new passphrase"  # noqa: S105  # test data, not a credential


@pytest.fixture
async def guest(db_app: FastAPI) -> AsyncIterator[AsyncClient]:
    """The invited person: a client with no session."""
    async with client_for(db_app) as client:
        yield client


@pytest.fixture
def workspace(db: Session) -> Workspace:
    return make_workspace(db)


@pytest.fixture
def admin(db_client: AsyncClient, db: Session, workspace: Workspace) -> User:
    user = make_workspace_user(db, workspace, Role.ADMIN)
    sign_in(db_client, db, user.id, workspace.id)
    return user


def _email() -> str:
    return f"invited-{uuid.uuid4().hex[:8]}@example.com"


async def _invite(client: AsyncClient, email: str, role: Role = Role.DEVELOPER) -> Response:
    return await client.post(MEMBERS, json={"email": email, "role": role.value}, headers=ORIGIN)


async def _token(client: AsyncClient, email: str, role: Role = Role.DEVELOPER) -> str:
    response = await _invite(client, email, role)
    assert response.status_code == 201, response.text
    return str(response.json()["invite_url"].split("#", 1)[1])


async def _accept(client: AsyncClient, token: str, password: str = PASSWORD) -> Response:
    body = {"token": token, "display_name": " Invited Person ", "password": password}
    return await client.post(ACCEPT, json=body, headers=ORIGIN)


async def _login(client: AsyncClient, email: str, password: str) -> int:
    body = {"email": email, "password": password}
    response = await client.post("/api/v1/auth/login", json=body, headers=ORIGIN)
    client.cookies.clear()
    return response.status_code


def _counts(db: Session) -> list[int]:
    """What a refusal must leave alone: users, memberships, open invites and audit entries."""
    return [
        db.scalar(select(func.count()).select_from(model)) or 0
        for model in (User, WorkspaceMember, MemberInvite, AuditLog)
    ]


def _invites(db: Session, workspace: Workspace) -> list[str]:
    return sorted(
        db.scalars(select(MemberInvite.email).where(MemberInvite.workspace_id == workspace.id))
    )


def _audit(db: Session, workspace: Workspace, action: str) -> AuditLog:
    return db.scalars(
        select(AuditLog).where(AuditLog.workspace_id == workspace.id, AuditLog.action == action)
    ).one()


def _password_hash(db: Session, user_id: uuid.UUID) -> str | None:
    return db.scalar(select(User.password_hash).where(User.id == user_id))


def _refused(response: Response) -> None:
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "invalid_invite"


async def test_an_invited_person_joins_with_their_own_password_and_the_invited_role(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    email = _email()
    before = datetime.now(UTC)

    response = await _invite(db_client, f"  {email.upper()} ", Role.REVIEWER)

    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["email"], body["role"]) == (email, "reviewer")
    assert body["invite_url"].startswith(f"{SITE_ORIGIN}/invite#")
    lifetime = datetime.fromisoformat(body["expires_at"]) - before
    assert timedelta(days=7) <= lifetime < timedelta(days=7, minutes=1)
    token = body["invite_url"].split("#", 1)[1]
    invite = db.scalars(select(MemberInvite)).one()
    assert invite.token_hash == hashlib.sha256(token.encode()).digest()
    assert (str(invite.id), invite.email, invite.created_by) == (body["id"], email, admin.id)
    invited = _audit(db, workspace, "member.invited")
    assert (invited.target_type, str(invited.target_id)) == ("member_invite", body["id"])
    assert invited.details_json == {"role": "reviewer"}
    assert invited.actor_id == admin.id

    accepted = await _accept(guest, token)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == {"email": email}
    assert "set-cookie" not in accepted.headers
    user = identity.get_user_by_email(db, email)
    assert user is not None and user.display_name == "Invited Person"
    membership = db.scalars(select(WorkspaceMember).where(WorkspaceMember.user_id == user.id)).one()
    assert (membership.workspace_id, membership.role) == (workspace.id, "reviewer")
    assert _invites(db, workspace) == []
    joined = _audit(db, workspace, "member.joined")
    assert (joined.actor_id, joined.target_type, joined.target_id) == (
        user.id,
        "user",
        user.id,
    )
    assert joined.details_json == {"role": "reviewer", "invite_id": body["id"]}
    assert await _login(guest, email, PASSWORD) == 200


async def test_the_token_never_reaches_logs_audit_entries_or_reads(
    capsys: pytest.CaptureFixture[str],
    db_client: AsyncClient,
    guest: AsyncClient,
    db: Session,
    workspace: Workspace,
    admin: User,
) -> None:
    email = _email()
    token = await _token(db_client, email)
    assert (await _accept(guest, token)).status_code == 200
    _refused(await _accept(guest, token))

    listed = await db_client.get(MEMBERS)

    assert token not in listed.text
    captured = capsys.readouterr()
    logged = captured.out + captured.err
    # The control: the capture really sees the application's log lines.
    assert "invite refused" in logged
    for secret in (token, PASSWORD, email):
        assert secret not in logged
    entries = db.scalars(select(AuditLog).where(AuditLog.workspace_id == workspace.id))
    stored = json.dumps([entry.details_json for entry in entries])
    for secret in (token, PASSWORD, email, "invite#"):
        assert secret not in stored


async def test_a_wrong_expired_or_used_link_is_refused_and_writes_nothing(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    token = await _token(db_client, _email())
    expires_at = db.scalars(select(MemberInvite.expires_at)).one()
    before = _counts(db)

    wrong = await _accept(guest, "x" * 43)
    _refused(wrong)
    # A link is dead from the instant it expires, not only after it.
    with pytest.raises(member_service.InvalidInviteError):
        member_service.accept_invite(
            db, token=token, display_name="Late", password=PASSWORD, now=expires_at
        )
    db.execute(update(MemberInvite).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    expired = await _accept(guest, token)
    _refused(expired)
    assert _counts(db) == before

    db.execute(update(MemberInvite).values(expires_at=expires_at))
    assert (await _accept(guest, token)).status_code == 200
    before = _counts(db)
    used = await _accept(guest, token)

    _refused(used)
    assert used.json() == expired.json() == wrong.json()
    assert _counts(db) == before


async def test_inviting_again_replaces_the_earlier_link(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    email = _email()
    first = await _token(db_client, email, Role.ADMIN)
    second = await _token(db_client, email, Role.VIEWER)

    assert _invites(db, workspace) == [email]
    _refused(await _accept(guest, first))
    assert (await _accept(guest, second)).status_code == 200
    assert _audit(db, workspace, "member.joined").details_json["role"] == "viewer"


async def test_an_expired_invite_is_deleted_by_the_next_one(
    db_client: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    await _token(db_client, _email())
    db.execute(update(MemberInvite).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    email = _email()

    await _token(db_client, email)

    assert _invites(db, workspace) == [email]


async def test_an_account_in_use_cant_be_invited(
    db_client: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    member = make_workspace_user(db, workspace, Role.VIEWER)
    elsewhere = make_workspace_user(db, make_workspace(db), Role.VIEWER)
    disabled = make_user(db, status="disabled")
    before = _counts(db)

    responses = [await _invite(db_client, u.email) for u in (member, elsewhere, disabled)]

    assert [r.status_code for r in responses] == [409, 409, 409]
    assert responses[0].json()["error"]["code"] == "already_member"
    # Nothing tells this workspace's member from another's.
    assert responses[0].json() == responses[1].json() == responses[2].json()
    assert _counts(db) == before


@pytest.mark.parametrize("change", ["joined_elsewhere", "disabled"])
async def test_a_link_cant_take_over_an_account_that_is_in_use_by_now(
    db_client: AsyncClient,
    guest: AsyncClient,
    db: Session,
    workspace: Workspace,
    admin: User,
    change: str,
) -> None:
    email = _email()
    token = await _token(db_client, email)
    user = make_user(db, email=email)
    if change == "joined_elsewhere":
        make_member(db, make_workspace(db), user, Role.ADMIN)
    else:
        user.status = "disabled"
        db.flush()
    password_hash = _password_hash(db, user.id)
    before = _counts(db)

    _refused(await _accept(guest, token))

    assert _password_hash(db, user.id) == password_hash
    assert _counts(db) == before


async def test_losing_a_race_for_the_account_keeps_the_invite_and_writes_nothing(
    db_client: AsyncClient,
    guest: AsyncClient,
    db: Session,
    workspace: Workspace,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = _email()
    token = await _token(db_client, email)
    make_user(db, email=email)
    before = _counts(db)
    # As if another request inserted the user after this one looked for it.
    monkeypatch.setattr(identity, "lock_user_by_email", lambda db, email: None)

    _refused(await _accept(guest, token))

    assert _counts(db) == before


async def test_a_removed_member_is_invited_back_on_the_same_account(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    member = make_workspace_user(db, workspace, Role.DEVELOPER)
    member_id, email, name = member.id, member.email, member.display_name
    removed = await db_client.delete(f"{MEMBERS}/{member_id}", headers=ORIGIN)
    assert removed.status_code == 204

    token = await _token(db_client, email, Role.VIEWER)
    assert (await _accept(guest, token)).status_code == 200

    user = identity.get_user_by_email(db, email)
    assert user is not None and user.id == member_id
    # History shows the name live, so whoever opens the link can't relabel past actions.
    db.refresh(user)
    assert user.display_name == name
    assert await _login(guest, email, DEFAULT_PASSWORD) == 401
    assert await _login(guest, email, PASSWORD) == 200


@pytest.mark.parametrize("action", ["demote", "remove"])
async def test_demoting_or_removing_an_admin_cancels_the_invites_they_sent(
    db_app: FastAPI,
    db_client: AsyncClient,
    guest: AsyncClient,
    db: Session,
    workspace: Workspace,
    admin: User,
    action: str,
) -> None:
    kept = _email()
    await _token(db_client, kept)
    other = make_workspace_user(db, workspace, Role.ADMIN)
    async with client_for(db_app) as other_client:
        sign_in(other_client, db, other.id, workspace.id)
        token = await _token(other_client, _email(), Role.ADMIN)

    if action == "demote":
        response = await db_client.patch(
            f"{MEMBERS}/{other.id}", json={"role": "viewer"}, headers=ORIGIN
        )
        assert response.status_code == 200
    else:
        response = await db_client.delete(f"{MEMBERS}/{other.id}", headers=ORIGIN)
        assert response.status_code == 204

    assert _invites(db, workspace) == [kept]
    _refused(await _accept(guest, token))


async def test_an_invite_another_admin_renewed_survives_the_first_ones_demotion(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    email = _email()
    await _token(db_client, email)
    other = make_workspace_user(db, workspace, Role.ADMIN)
    sign_in(db_client, db, other.id, workspace.id)
    token = await _token(db_client, email)

    demoted = await db_client.patch(
        f"{MEMBERS}/{admin.id}", json={"role": "viewer"}, headers=ORIGIN
    )

    assert demoted.status_code == 200
    assert (await _accept(guest, token)).status_code == 200


def test_an_admin_demoted_while_the_request_ran_creates_no_link(
    db: Session, workspace: Workspace
) -> None:
    user = make_workspace_user(db, workspace, Role.VIEWER)
    stale = Principal(user.id, workspace.id, Role.ADMIN, uuid.uuid4())
    before = _counts(db)

    with pytest.raises(ForbiddenError):
        member_service.invite_member(
            db, stale, email=_email(), role=Role.ADMIN, site_origin=SITE_ORIGIN
        )

    assert _counts(db) == before


@pytest.mark.parametrize("password", ["Zq9#v", "x" * 1025])
async def test_a_refused_password_is_not_echoed_and_the_link_still_works(
    db_client: AsyncClient, guest: AsyncClient, admin: User, password: str
) -> None:
    token = await _token(db_client, _email())

    response = await _accept(guest, token, password)

    assert response.status_code == 422
    assert password not in response.text and token not in response.text
    assert (await _accept(guest, token)).status_code == 200


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_invites(
    db_client: AsyncClient, db: Session, workspace: Workspace, role: Role
) -> None:
    user = make_workspace_user(db, workspace, role)
    sign_in(db_client, db, user.id, workspace.id)
    before = _counts(db)

    response = await _invite(db_client, _email())

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert _counts(db) == before


async def test_a_foreign_origin_is_refused_on_both_routes(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    token = await _token(db_client, _email())
    foreign = {"Origin": "https://evil.example.com"}
    before = _counts(db)

    invited = await db_client.post(
        MEMBERS, json={"email": _email(), "role": "admin"}, headers=foreign
    )
    accepted = await guest.post(
        ACCEPT,
        json={"token": token, "display_name": "Eve", "password": PASSWORD},
        headers=foreign,
    )

    assert (invited.status_code, accepted.status_code) == (403, 403)
    assert _counts(db) == before


@pytest.mark.parametrize("disabled", ["user", "membership"])
async def test_a_disabled_admins_link_is_refused(
    db_client: AsyncClient,
    guest: AsyncClient,
    db: Session,
    workspace: Workspace,
    admin: User,
    disabled: str,
) -> None:
    token = await _token(db_client, _email(), Role.ADMIN)
    if disabled == "user":
        db.execute(update(User).where(User.id == admin.id).values(status="disabled"))
    else:
        db.execute(
            update(WorkspaceMember)
            .where(WorkspaceMember.user_id == admin.id)
            .values(membership_status="disabled")
        )
    before = _counts(db)

    _refused(await _accept(guest, token))

    assert _counts(db) == before


async def test_removing_a_member_cancels_an_invite_addressed_to_them(
    db_client: AsyncClient, guest: AsyncClient, db: Session, workspace: Workspace, admin: User
) -> None:
    email = _email()
    token = await _token(db_client, email)
    # They joined through an earlier link while this one was being created.
    member = make_user(db, email=email)
    make_member(db, workspace, member, Role.DEVELOPER)
    other = _email()
    await _token(db_client, other)

    removed = await db_client.delete(f"{MEMBERS}/{member.id}", headers=ORIGIN)

    assert removed.status_code == 204
    assert _invites(db, workspace) == [other]
    _refused(await _accept(guest, token))


async def test_a_nul_character_is_422_and_the_link_still_works(
    db_client: AsyncClient, guest: AsyncClient, admin: User
) -> None:
    token = await _token(db_client, _email())

    invited = await _invite(db_client, "a\x00b@example.com")
    body = {"token": token, "display_name": "Nia\x00", "password": PASSWORD}
    accepted = await guest.post(ACCEPT, json=body, headers=ORIGIN)

    assert (invited.status_code, accepted.status_code) == (422, 422)
    assert (await _accept(guest, token)).status_code == 200
