"""Member removal against requests, logins and invite accepts (SCRUM-151).

Each race is forced, never timed: one side holds its uncommitted change while the other runs
on its own connection, until Postgres reports it blocked or it has finished.
"""

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any, Literal, Self

import pytest
from sqlalchemy import Connection, Engine, delete, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import UnauthorizedError
from app.core.passwords import verify_password
from app.core.permissions import Role
from app.models import (
    AuditLog,
    LoginAttempt,
    MemberInvite,
    User,
    UserSession,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import UserStatus
from app.repositories import identity
from app.services import auth_service, member_service
from app.services.auth_service import Principal
from tests.factories import DEFAULT_PASSWORD, make_workspace, make_workspace_user

SETTLE_TIMEOUT = 10.0
CLIENT_IP = "203.0.113.7"
FIRST_PASSWORD = "the first passphrase"  # noqa: S105  # test data, not a credential
SECOND_PASSWORD = "the second passphrase"  # noqa: S105  # test data, not a credential


class Call[T]:
    """A service call on its own connection, in its own thread."""

    def __init__(self, engine: Engine, action: Callable[[Session], T]) -> None:
        self._engine = engine
        self._action = action
        self._thread: threading.Thread | None = None
        self._pid = 0
        self._results: list[T] = []
        self._error: Exception | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        # Runs after the other side's session has closed, so nothing is left to wait for.
        if self._thread is not None:
            self._thread.join(SETTLE_TIMEOUT)

    def start(self) -> Literal["finished", "blocked"]:
        """Run the call until it returns or waits for another transaction's lock."""
        connection = self._engine.connect()
        self._pid = connection.scalar(select(func.pg_backend_pid())) or 0
        connection.rollback()  # or the Session's commits would never reach the database
        self._thread = threading.Thread(target=self._run, args=(connection,), daemon=True)
        self._thread.start()
        return self._settle(self._thread)

    def result(self) -> T:
        """What the call returned, or the error it raised."""
        assert self._thread is not None, "the call never started"
        self._thread.join(SETTLE_TIMEOUT)
        assert not self._thread.is_alive(), "the call is still waiting"
        if self._error is not None:
            raise self._error
        return self._results[0]

    def _run(self, connection: Connection) -> None:
        try:
            with connection, Session(bind=connection, expire_on_commit=False) as db:
                self._results.append(self._action(db))
        except Exception as error:
            self._error = error

    def _settle(self, thread: threading.Thread) -> Literal["finished", "blocked"]:
        deadline = time.monotonic() + SETTLE_TIMEOUT
        blocked = text("SELECT cardinality(pg_blocking_pids(:pid)) > 0")
        with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
            while time.monotonic() < deadline:
                thread.join(0.01)
                if not thread.is_alive():
                    return "finished"
                if observer.scalar(blocked, {"pid": self._pid}):
                    return "blocked"
        raise AssertionError("the call neither finished nor blocked")


@dataclass
class Team:
    """A committed workspace with two Admins and one Developer."""

    engine: Engine
    factory: sessionmaker[Session]
    admin: Principal
    inviter: Principal
    developer_id: uuid.UUID
    developer_email: str
    emails: list[str] = field(default_factory=list)

    @property
    def workspace_id(self) -> uuid.UUID:
        return self.admin.workspace_id

    def remove_developer(self, db: Session) -> None:
        member_service.remove_member(db, self.admin, self.developer_id)

    def invite(self, email: str | None = None) -> tuple[str, str]:
        """An open invite from ``inviter``: its email and token."""
        email = email or f"invitee-{uuid.uuid4().hex[:8]}@example.com"
        self.emails.append(email)
        with self.factory() as db:
            invite = member_service.invite_member(
                db,
                self.inviter,
                email=email,
                role=Role.DEVELOPER,
                site_origin="http://localhost:3000",
            )
        return email, invite.invite_url.split("#", 1)[1]

    def session_count(self) -> int:
        statement = select(func.count()).where(UserSession.workspace_id == self.workspace_id)
        with self.factory() as db:
            return db.scalar(statement.select_from(UserSession)) or 0

    def login_outcomes(self) -> list[bool]:
        statement = select(LoginAttempt.succeeded).where(LoginAttempt.email == self.developer_email)
        with self.factory() as db:
            return list(db.scalars(statement))

    def is_member(self, user_id: uuid.UUID) -> bool:
        with self.factory() as db:
            return db.get(WorkspaceMember, (self.workspace_id, user_id)) is not None

    def users_and_members(self, email: str) -> tuple[list[User], int]:
        with self.factory() as db:
            users = list(db.scalars(select(User).where(User.email == email)))
            members = db.scalar(
                select(func.count())
                .select_from(WorkspaceMember)
                .join(User, User.id == WorkspaceMember.user_id)
                .where(User.email == email)
            )
        return users, members or 0

    def invite_count(self) -> int:
        statement = select(func.count()).where(MemberInvite.workspace_id == self.workspace_id)
        with self.factory() as db:
            return db.scalar(statement.select_from(MemberInvite)) or 0


@pytest.fixture
def team(engine: Engine) -> Iterator[Team]:
    """Really committed, unlike ``db``: the races need several connections."""
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as db:
        workspace = make_workspace(db)
        admin, inviter, developer = (
            make_workspace_user(db, workspace, role)
            for role in (Role.ADMIN, Role.ADMIN, Role.DEVELOPER)
        )
        db.commit()
    team = Team(
        engine=engine,
        factory=factory,
        admin=Principal(admin.id, workspace.id, Role.ADMIN, uuid.uuid4()),
        inviter=Principal(inviter.id, workspace.id, Role.ADMIN, uuid.uuid4()),
        developer_id=developer.id,
        developer_email=developer.email,
        emails=[admin.email, inviter.email, developer.email],
    )
    try:
        yield team
    finally:
        with engine.begin() as connection:
            # audit_logs is append-only by trigger; replica mode also skips FK cascades.
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(delete(AuditLog).where(AuditLog.workspace_id == workspace.id))
            connection.execute(text("SET LOCAL session_replication_role = origin"))
            connection.execute(
                delete(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id)
            )
            connection.execute(delete(User).where(User.email.in_(team.emails)))
            connection.execute(delete(Workspace).where(Workspace.id == workspace.id))
            connection.execute(delete(LoginAttempt).where(LoginAttempt.email.in_(team.emails)))


def after_first_call(
    monkeypatch: pytest.MonkeyPatch, name: str, action: Callable[[], object]
) -> None:
    """Run ``action`` right after the first call of ``identity.<name>`` returns."""
    real = getattr(identity, name)
    called = False

    def hooked(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        result = real(*args, **kwargs)
        if not called:
            called = True
            action()
        return result

    monkeypatch.setattr(identity, name, hooked)


def hold_commit(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make the service's commit only flush; the returned function commits for real."""
    commit = db.commit
    monkeypatch.setattr(db, "commit", db.flush)
    return commit


def open_session(team: Team, *, now: datetime | None = None) -> str:
    with team.factory() as db:
        token = auth_service.create_session(db, team.developer_id, team.workspace_id, now=now)
        db.commit()
    return token


def log_in(
    team: Team,
    db: Session,
    *,
    password: str = DEFAULT_PASSWORD,
    previous_token: str | None = None,
) -> None:
    auth_service.login(
        db,
        team.developer_email,
        password,
        client_ip=CLIENT_IP,
        previous_token=previous_token,
    )


def accept(db: Session, token: str, password: str) -> str:
    return member_service.accept_invite(db, token=token, display_name="Invitee", password=password)


def test_request_racing_a_removal_is_unauthorized(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    token = open_session(team, now=now - timedelta(minutes=5))

    with Call(team.engine, team.remove_developer) as removal, team.factory() as db:
        after_first_call(monkeypatch, "get_active_membership", removal.start)
        with pytest.raises(UnauthorizedError) as refused:
            auth_service.resolve_session(db, token, now=now)
        removal.result()

    assert refused.value.code == "unauthorized"
    assert team.session_count() == 0


def test_login_racing_a_removal_succeeds_and_its_session_is_removed(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Call(team.engine, team.remove_developer) as removal, team.factory() as db:
        # The login has read the membership and not yet inserted its session.
        after_first_call(monkeypatch, "get_workspace", removal.start)
        log_in(team, db)
        removal.result()

    assert not team.is_member(team.developer_id)
    assert team.session_count() == 0


def test_login_with_an_old_cookie_racing_a_removal_does_not_deadlock(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_token = open_session(team)

    with Call(team.engine, team.remove_developer) as removal, team.factory() as db:
        # The login holds the old session's row, which the removal cascades to.
        after_first_call(monkeypatch, "delete_session", removal.start)
        log_in(team, db, previous_token=old_token)
        removal.result()

    assert not team.is_member(team.developer_id)
    assert team.session_count() == 0


def test_login_waits_for_an_uncommitted_removal_and_is_refused(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        Call(team.engine, lambda other: log_in(team, other)) as login,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        team.remove_developer(db)
        assert login.start() == "blocked"
        commit()
        with pytest.raises(auth_service.InvalidCredentialsError):
            login.result()

    assert team.session_count() == 0
    assert team.login_outcomes() == [False]


def password_hash_of(team: Team, email: str) -> str:
    users, _ = team.users_and_members(email)
    return users[0].password_hash


def log_in_while_the_invite_is_accepted(team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer is removed and invited again, and accepts the new invite (a new password)
    between the login's read of the user and its session."""
    with team.factory() as db:
        team.remove_developer(db)
    _, token = team.invite(team.developer_email)

    with (
        Call(team.engine, lambda other: accept(other, token, SECOND_PASSWORD)) as accepting,
        team.factory() as db,
    ):

        def accept_now() -> None:
            assert accepting.start() == "finished"

        after_first_call(monkeypatch, "get_user_by_email", accept_now)
        with pytest.raises(auth_service.InvalidCredentialsError):
            log_in(team, db)
        accepting.result()


@pytest.mark.parametrize("old_hash_needs_rehash", [False, True], ids=["current", "rehash"])
def test_login_with_a_password_replaced_during_the_check_is_refused(
    team: Team, monkeypatch: pytest.MonkeyPatch, old_hash_needs_rehash: bool
) -> None:
    if old_hash_needs_rehash:
        monkeypatch.setattr(auth_service, "needs_rehash", lambda _hash: True)

    log_in_while_the_invite_is_accepted(team, monkeypatch)

    assert team.session_count() == 0
    assert team.login_outcomes() == [False]
    new_hash = password_hash_of(team, team.developer_email)
    assert verify_password(new_hash, SECOND_PASSWORD)
    assert not verify_password(new_hash, DEFAULT_PASSWORD)


def test_login_with_the_new_password_works_after_the_refusal(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in_while_the_invite_is_accepted(team, monkeypatch)

    with team.factory() as db:
        log_in(team, db, password=SECOND_PASSWORD)

    assert team.session_count() == 1
    assert sorted(team.login_outcomes()) == [False, True]


def test_login_of_a_user_disabled_during_the_check_is_refused(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    def disable(db: Session) -> None:
        db.execute(
            update(User)
            .where(User.id == team.developer_id)
            .values(status=UserStatus.DISABLED.value)
        )
        db.commit()

    with Call(team.engine, disable) as disabling, team.factory() as db:

        def disable_now() -> None:
            assert disabling.start() == "finished"

        after_first_call(monkeypatch, "get_user_by_email", disable_now)
        with pytest.raises(auth_service.InvalidCredentialsError):
            log_in(team, db)
        disabling.result()

    # The membership stays active, so only the re-read of the user can refuse this.
    assert team.is_member(team.developer_id)
    assert team.session_count() == 0
    assert team.login_outcomes() == [False]


def test_two_accepts_of_one_invite_create_one_account(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    email, token = team.invite()
    reasons: list[str] = []
    refused = member_service._refused

    def record(reason: str) -> member_service.InvalidInviteError:
        reasons.append(reason)
        return refused(reason)

    monkeypatch.setattr(member_service, "_refused", record)

    with (
        Call(team.engine, lambda other: accept(other, token, SECOND_PASSWORD)) as second,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        accept(db, token, FIRST_PASSWORD)
        assert second.start() == "blocked"
        commit()
        with pytest.raises(member_service.InvalidInviteError):
            second.result()

    users, members = team.users_and_members(email)
    assert len(users) == 1
    assert members == 1
    assert verify_password(users[0].password_hash, FIRST_PASSWORD)
    # The claim itself refused it, not the later "this account already has a membership".
    assert reasons == ["unknown_or_expired"]


def demote_inviter(team: Team, db: Session) -> None:
    member_service.update_role(db, team.admin, team.inviter.user_id, Role.DEVELOPER)


def remove_inviter(team: Team, db: Session) -> None:
    member_service.remove_member(db, team.admin, team.inviter.user_id)


INVITER_CHANGES = pytest.mark.parametrize(
    "change", [demote_inviter, remove_inviter], ids=["demoted", "removed"]
)


@INVITER_CHANGES
def test_accept_waiting_for_the_inviter_to_lose_admin_is_refused(
    team: Team, monkeypatch: pytest.MonkeyPatch, change: Callable[[Team, Session], None]
) -> None:
    email, token = team.invite()

    with (
        Call(team.engine, lambda other: accept(other, token, FIRST_PASSWORD)) as accepting,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        change(team, db)
        assert accepting.start() == "blocked"
        commit()
        with pytest.raises(member_service.InvalidInviteError):
            accepting.result()

    assert team.users_and_members(email) == ([], 0)


@INVITER_CHANGES
def test_inviter_losing_admin_waits_for_an_accept_and_keeps_the_new_member(
    team: Team, monkeypatch: pytest.MonkeyPatch, change: Callable[[Team, Session], None]
) -> None:
    email, token = team.invite()

    with (
        Call(team.engine, lambda other: change(team, other)) as changing,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        accept(db, token, FIRST_PASSWORD)
        assert changing.start() == "blocked"
        commit()
        changing.result()

    users, members = team.users_and_members(email)
    assert len(users) == 1
    assert members == 1
    assert team.invite_count() == 0
