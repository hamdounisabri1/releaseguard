"""Membership changes against requests, logins, invite accepts, approval decisions and the
changes a member makes: deployments, rollbacks, policy, settings, releases, applications, the
setup pull request, the GitHub integration and the GitHub App setup (SCRUM-151, SCRUM-152,
SCRUM-154, SCRUM-155, SCRUM-156, SCRUM-157).

Each race is forced, never timed: one side holds its uncommitted change while the other runs
on its own connection, until Postgres reports it blocked or it has finished.
"""

import base64
import hashlib
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import ModuleType, TracebackType
from typing import Any, Literal, NamedTuple, Self

import pytest
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, delete, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError
from app.core.passwords import verify_password
from app.core.permissions import Role
from app.models import (
    Application,
    ApprovalDecision,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Environment,
    Integration,
    Job,
    LoginAttempt,
    MemberInvite,
    Release,
    SetupPullRequest,
    User,
    UserSession,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import (
    ApplicationStatus,
    ApprovalDecisionType,
    DeploymentStatus,
    EnvironmentType,
    IntegrationStatus,
    MembershipStatus,
    UserStatus,
)
from app.models.integrations import GitHubAppRegistration
from app.repositories import deployments as deployment_repository
from app.repositories import github_app_registrations, identity, members
from app.repositories import integrations as integration_repository
from app.schemas.applications import ApplicationCreate, ApplicationUpdate
from app.schemas.approvals import DecisionCreate
from app.schemas.deployments import DeploymentCreate, RollbackCreate
from app.schemas.environments import EnvironmentPolicyUpdate, EnvironmentUpdate
from app.schemas.integrations import GitHubInstallCallback
from app.schemas.releases import ReleaseCreate
from app.schemas.setup_pull_requests import SetupPullRequestCreate
from app.schemas.workspace import WorkspaceSettingsUpdate
from app.services import (
    application_service,
    approval_service,
    auth_service,
    deployment_service,
    environment_service,
    github_app_manifest_service,
    integration_service,
    member_service,
    release_service,
    rollback_service,
    setup_pr_service,
    workspace_service,
)
from app.services.application_service import ApplicationArchivedError
from app.services.auth_service import Principal
from app.services.deployment_service import NotRequesterError
from app.services.integration_service import InstallationInfo, VerificationRefused
from tests.conftest import TEST_DATABASE_URL
from tests.factories import (
    DEFAULT_PASSWORD,
    digest,
    make_application,
    make_approval_request,
    make_deployment,
    make_environment,
    make_integration,
    make_release,
    make_workspace,
    make_workspace_user,
)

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
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    action: Callable[[], object],
    *,
    module: ModuleType = identity,
) -> None:
    """Run ``action`` right after the first call of ``module.<name>`` returns."""
    real = getattr(module, name)
    called = False

    def hooked(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        result = real(*args, **kwargs)
        if not called:
            called = True
            action()
        return result

    monkeypatch.setattr(module, name, hooked)


def hold_commit(db: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make the service's commit only flush; the returned function commits for real."""
    commit = db.commit
    monkeypatch.setattr(db, "commit", db.flush)
    return commit


def open_session(
    team: Team, *, now: datetime | None = None, user_id: uuid.UUID | None = None
) -> str:
    with team.factory() as db:
        token = auth_service.create_session(
            db, user_id or team.developer_id, team.workspace_id, now=now
        )
        db.commit()
    return token


def log_in(
    team: Team,
    db: Session,
    *,
    email: str | None = None,
    password: str = DEFAULT_PASSWORD,
    previous_token: str | None = None,
) -> None:
    auth_service.login(
        db,
        email or team.developer_email,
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


class Outcome(NamedTuple):
    """What a decision leaves behind."""

    status: str
    decisions: int
    audit_entries: int
    jobs: int


UNDECIDED = Outcome("awaiting_approval", 0, 0, 0)
APPROVED = Outcome("queued", 1, 1, 1)


@dataclass
class Approval:
    """A committed deployment awaiting approval, decided by ``team.inviter`` (an Admin)."""

    team: Team
    deployment_id: uuid.UUID

    def approve(self, db: Session) -> None:
        # As in a real request: the membership is already in the Session when the service runs.
        # Held in a local, since the identity map alone doesn't keep it.
        caller = self.team.inviter
        membership = identity.get_active_membership(db, caller.workspace_id, caller.user_id)
        assert membership is not None
        approval_service.decide(
            db,
            caller,
            self.deployment_id,
            DecisionCreate(decision=ApprovalDecisionType.APPROVE),
        )

    def outcome(self) -> Outcome:
        decided = select(func.count()).where(ApprovalDecision.deployment_id == self.deployment_id)
        audited = select(func.count()).where(
            AuditLog.target_id == self.deployment_id,
            AuditLog.action == "deployment.approval_decided",
        )
        queued = select(func.count()).where(Job.workspace_id == self.team.workspace_id)
        with self.team.factory() as db:
            return Outcome(
                db.get_one(Deployment, self.deployment_id).status,
                db.scalar(decided.select_from(ApprovalDecision)) or 0,
                db.scalar(audited.select_from(AuditLog)) or 0,
                db.scalar(queued.select_from(Job)) or 0,
            )


@pytest.fixture
def approval(team: Team) -> Iterator[Approval]:
    """Removed again before ``team`` tears its workspace down."""
    with team.factory() as db:
        application = make_application(db, db.get_one(Workspace, team.workspace_id))
        environment = make_environment(db, application, EnvironmentType.PRODUCTION)
        deployment = make_approval_request(db, make_release(db, application), environment)
        db.commit()
    try:
        yield Approval(team, deployment.id)
    finally:
        delete_deployments(team)


def delete_deployments(team: Team) -> None:
    """The workspace's applications and everything under them."""
    with team.engine.begin() as connection:
        # Events and decisions are append-only by trigger; replica mode also skips FKs.
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for model in (
            Job,
            ApprovalDecision,
            DeploymentEvent,
            Deployment,
            Release,
            Environment,
            SetupPullRequest,
            Integration,
            Application,
        ):
            connection.execute(delete(model).where(model.workspace_id == team.workspace_id))


def disable_inviter(team: Team, db: Session) -> None:
    db.execute(
        update(WorkspaceMember)
        .where(
            WorkspaceMember.workspace_id == team.workspace_id,
            WorkspaceMember.user_id == team.inviter.user_id,
        )
        .values(membership_status=MembershipStatus.DISABLED.value)
    )
    db.commit()


def change_after_the_deployment_is_locked(
    team: Team, monkeypatch: pytest.MonkeyPatch, change: Callable[[Team, Session], None]
) -> None:
    """Commit ``change`` once the service holds the deployment, before it goes on."""

    def commit_change() -> None:
        with team.factory() as other:
            change(team, other)

    after_first_call(monkeypatch, "get_for_update", commit_change, module=deployment_repository)


@pytest.mark.parametrize(
    "change",
    [demote_inviter, remove_inviter, disable_inviter],
    ids=["demoted", "removed", "disabled"],
)
def test_a_decision_by_a_caller_who_just_lost_the_right_is_refused(
    approval: Approval,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[Team, Session], None],
) -> None:
    change_after_the_deployment_is_locked(approval.team, monkeypatch, change)

    with approval.team.factory() as db, pytest.raises(ForbiddenError) as refused:
        approval.approve(db)

    assert refused.value.code == "forbidden"
    assert approval.outcome() == UNDECIDED


@INVITER_CHANGES
def test_a_decision_waiting_for_the_caller_to_lose_the_right_is_refused(
    approval: Approval,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[Team, Session], None],
) -> None:
    team = approval.team

    with (
        Call(team.engine, approval.approve) as deciding,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        change(team, db)
        assert deciding.start() == "blocked"
        commit()
        with pytest.raises(ForbiddenError) as refused:
            deciding.result()

    assert refused.value.code == "forbidden"
    assert approval.outcome() == UNDECIDED


@INVITER_CHANGES
def test_losing_the_right_waits_for_a_decision_and_keeps_it(
    approval: Approval,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[Team, Session], None],
) -> None:
    team = approval.team

    with (
        Call(team.engine, lambda other: change(team, other)) as changing,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        approval.approve(db)
        assert changing.start() == "blocked"
        commit()
        changing.result()

    assert approval.outcome() == APPROVED


def test_an_admin_who_just_became_a_reviewer_may_still_decide(
    approval: Approval, monkeypatch: pytest.MonkeyPatch
) -> None:
    def make_reviewer(team: Team, db: Session) -> None:
        member_service.update_role(db, team.admin, team.inviter.user_id, Role.REVIEWER)

    change_after_the_deployment_is_locked(approval.team, monkeypatch, make_reviewer)

    with approval.team.factory() as db:
        approval.approve(db)

    assert approval.outcome() == APPROVED


# --- Starting the GitHub App setup while the Admin's session is deleted (SCRUM-152) ---


@pytest.fixture
def setup_team(team: Team) -> Iterator[Team]:
    """``team``, without the GitHub App registrations a test committed."""
    yield team
    with team.factory() as db:
        db.execute(
            delete(GitHubAppRegistration).where(
                GitHubAppRegistration.workspace_id == team.workspace_id
            )
        )
        db.commit()


def sign_in(team: Team, user_id: uuid.UUID) -> tuple[str, Principal]:
    """A real session, which the random ids in ``team``'s principals don't have."""
    token = open_session(team, user_id=user_id)
    with team.factory() as db:
        return token, auth_service.resolve_session(db, token)


def setup_settings(*, github_app_id: int | None = None) -> Settings:
    return Settings(
        _env_file=None,
        env="local",
        site_origin="http://localhost:3000",
        cors_origins=[],
        github_app_id=github_app_id,
        secrets_encryption_key=SecretStr(base64.b64encode(b"K" * 32).decode()),
    )


def start_setup(db: Session, principal: Principal) -> str:
    """Returns the state GitHub would send back to the callback."""
    return github_app_manifest_service.start(db, principal, setup_settings(), None)[1]


def registrations_of(team: Team) -> list[GitHubAppRegistration]:
    statement = (
        select(GitHubAppRegistration)
        .where(GitHubAppRegistration.workspace_id == team.workspace_id)
        .order_by(GitHubAppRegistration.created_at)
    )
    with team.factory() as db:
        return list(db.scalars(statement))


def setups_started(team: Team) -> int:
    statement = select(func.count(AuditLog.id)).where(
        AuditLog.workspace_id == team.workspace_id,
        AuditLog.action == "github_app.manifest_started",
    )
    with team.factory() as db:
        return db.scalar(statement) or 0


def by_removal(team: Team, db: Session, token: str) -> None:
    remove_inviter(team, db)


def by_logout(team: Team, db: Session, token: str) -> None:
    auth_service.logout(db, token)


def by_a_new_login(team: Team, db: Session, token: str) -> None:
    log_in(team, db, email=team.emails[1], previous_token=token)


@pytest.mark.parametrize(
    ("end", "error"),
    [(by_removal, ForbiddenError), (by_logout, UnauthorizedError)],
    ids=["removed", "logged-out"],
)
def test_app_setup_whose_caller_or_session_goes_mid_request_is_refused_and_writes_nothing(
    setup_team: Team,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Team, Session, str], None],
    error: type[Exception],
) -> None:
    team = setup_team
    _, other_admin = sign_in(team, team.admin.user_id)
    with team.factory() as db:
        start_setup(db, other_admin)
    [before] = registrations_of(team)
    token, principal = sign_in(team, team.inviter.user_id)
    states: list[str] = []

    with Call(team.engine, lambda db: end(team, db, token)) as ending, team.factory() as db:
        after_first_call(
            monkeypatch,
            "is_converting",
            lambda: states.append(ending.start()),
            module=github_app_registrations,
        )
        with pytest.raises(error):
            start_setup(db, principal)
        ending.result()

    assert states == ["finished"]
    [after] = registrations_of(team)
    assert (after.id, after.status, after.state_hash) == (
        before.id,
        "awaiting_callback",
        before.state_hash,
    )
    assert setups_started(team) == 1


@pytest.mark.parametrize(
    "end", [by_removal, by_logout, by_a_new_login], ids=["removed", "logged-out", "new-login"]
)
def test_app_setup_racing_the_end_of_its_session_does_not_deadlock(
    setup_team: Team,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Team, Session, str], None],
) -> None:
    team = setup_team
    token, principal = sign_in(team, team.inviter.user_id)
    with team.factory() as db:
        start_setup(db, principal)
    states: list[str] = []

    with Call(team.engine, lambda db: end(team, db, token)) as ending, team.factory() as db:
        # The setup holds the earlier registration's row, which deleting the session updates.
        after_first_call(
            monkeypatch,
            "supersede_awaiting",
            lambda: states.append(ending.start()),
            module=github_app_registrations,
        )
        start_setup(db, principal)
        ending.result()

    assert states == ["blocked"]
    old, new = registrations_of(team)
    assert (old.status, old.failure_reason) == ("failed", "superseded")
    assert (new.status, new.session_id) == ("awaiting_callback", None)


def test_app_setup_waits_for_an_uncommitted_removal_and_is_forbidden(
    setup_team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = setup_team
    _, principal = sign_in(team, team.inviter.user_id)

    with (
        Call(team.engine, lambda other: start_setup(other, principal)) as starting,
        team.factory() as db,
    ):
        commit = hold_commit(db, monkeypatch)
        remove_inviter(team, db)
        assert starting.start() == "blocked"
        commit()
        with pytest.raises(ForbiddenError) as refusal:
            starting.result()

    assert refusal.value.code == "forbidden"
    assert registrations_of(team) == []
    assert setups_started(team) == 0


# --- The setup callback while the Admin's session is deleted (SCRUM-156) ---


def manifest_actions(team: Team) -> list[str]:
    statement = select(AuditLog.action).where(
        AuditLog.workspace_id == team.workspace_id,
        AuditLog.action.startswith("github_app.manifest_"),
    )
    with team.factory() as db:
        return list(db.scalars(statement))


def jobs_of(team: Team) -> int:
    statement = select(func.count(Job.id)).where(Job.workspace_id == team.workspace_id)
    with team.factory() as db:
        return db.scalar(statement) or 0


@pytest.mark.parametrize(
    "end", [by_removal, by_logout, by_a_new_login], ids=["removed", "logged-out", "new-login"]
)
def test_app_setup_callback_racing_the_end_of_its_session_does_not_deadlock(
    setup_team: Team,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Team, Session, str], None],
) -> None:
    team = setup_team
    token, principal = sign_in(team, team.inviter.user_id)
    with team.factory() as db:
        state = start_setup(db, principal)
    states: list[str] = []

    with Call(team.engine, lambda db: end(team, db, token)) as ending, team.factory() as db:
        # The callback holds its registration's row, which deleting the session updates.
        after_first_call(
            monkeypatch,
            "claim_state",
            lambda: states.append(ending.start()),
            module=github_app_registrations,
        )
        # An App configured since the start makes the callback update that row a second time.
        with pytest.raises(ConflictError) as refusal:
            github_app_manifest_service.complete_callback(
                db, principal, setup_settings(github_app_id=1234), "a-manifest-code", state
            )
        ending.result()

    assert refusal.value.code == "github_app_configured"
    assert states == ["blocked"]
    [row] = registrations_of(team)
    assert (row.status, row.failure_reason) == ("failed", "already_configured")
    assert (row.code, row.state_hash, row.session_id) == (None, None, None)


@pytest.mark.parametrize(
    ("end", "error", "code"),
    [(by_removal, ForbiddenError, "forbidden"), (by_logout, UnauthorizedError, "unauthorized")],
    ids=["removed", "logged-out"],
)
def test_app_setup_callback_after_its_session_is_gone_is_refused_and_writes_nothing(
    setup_team: Team,
    end: Callable[[Team, Session, str], None],
    error: type[ForbiddenError | UnauthorizedError],
    code: str,
) -> None:
    team = setup_team
    token, principal = sign_in(team, team.inviter.user_id)
    with team.factory() as db:
        state = start_setup(db, principal)
    [before] = registrations_of(team)
    with team.factory() as db:
        end(team, db, token)

    with team.factory() as db, pytest.raises(error) as refusal:
        github_app_manifest_service.complete_callback(
            db, principal, setup_settings(), "a-manifest-code", state
        )

    assert refusal.value.code == code
    [after] = registrations_of(team)
    assert (after.status, after.code, after.state_hash) == (
        "awaiting_callback",
        None,
        before.state_hash,
    )
    assert jobs_of(team) == 0
    assert manifest_actions(team) == ["github_app.manifest_started"]


def test_app_setup_callback_waits_for_an_uncommitted_logout_and_is_unauthorized(
    setup_team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = setup_team
    token, principal = sign_in(team, team.inviter.user_id)
    with team.factory() as db:
        state = start_setup(db, principal)

    def call_back(db: Session) -> None:
        github_app_manifest_service.complete_callback(
            db, principal, setup_settings(), "a-manifest-code", state
        )

    with Call(team.engine, call_back) as calling, team.factory() as db:
        commit = hold_commit(db, monkeypatch)
        auth_service.logout(db, token)
        assert calling.start() == "blocked"
        commit()
        with pytest.raises(UnauthorizedError):
            calling.result()

    assert jobs_of(team) == 0
    assert manifest_actions(team) == ["github_app.manifest_started"]


# SCRUM-155 and SCRUM-157: a member who is removed or demoted while their own change runs.
# Membership changes lock the workspace row, then the membership, so a change that reads the
# membership under a lock takes it after the workspace row and before anything that row's removal
# cascades to.

INSTALL_STATE = "an-install-state-held-by-the-session"
PUBLIC_ORIGIN = "https://releaseguard.example.com"


@dataclass
class Targets:
    """What the changes act on. ``team.inviter`` is an Admin and makes every one of them."""

    team: Team
    development_id: uuid.UUID
    production_id: uuid.UUID
    release_id: uuid.UUID
    earlier_release_id: uuid.UUID
    own_request_id: uuid.UUID
    developers_request_id: uuid.UUID
    application_id: uuid.UUID
    repository_id: int
    integration_id: uuid.UUID
    installation_id: int
    manifest_state: str = ""


@pytest.fixture
def targets(setup_team: Team) -> Iterator[Targets]:
    """Removed again before ``setup_team`` tears down."""
    team = setup_team
    with team.factory() as db:
        workspace = db.get_one(Workspace, team.workspace_id)
        integration = make_integration(db, workspace)
        application = make_application(db, workspace)
        repository_id = uuid.uuid4().int % 10**9 + 1
        application.repository_id = repository_id
        development = make_environment(db, application, EnvironmentType.DEVELOPMENT)
        # So that registering a release really queues a deployment.
        development.policy = {**development.policy, "auto_deploy_on_release": True}
        staging = make_environment(db, application, EnvironmentType.STAGING)
        production = make_environment(db, application, EnvironmentType.PRODUCTION)
        earlier, current = make_release(db, application), make_release(db, application)
        make_deployment(db, earlier, production, DeploymentStatus.SUCCEEDED)
        production.current_deployment_id = make_deployment(
            db, current, production, DeploymentStatus.SUCCEEDED
        ).id
        own, developers = (
            make_approval_request(db, current, staging, requested_by=db.get_one(User, requester))
            for requester in (team.inviter.user_id, team.developer_id)
        )
        db.commit()
        targets = Targets(
            team,
            development.id,
            production.id,
            current.id,
            earlier.id,
            own.id,
            developers.id,
            application.id,
            repository_id,
            integration.id,
            integration.installation_id,
        )
    try:
        yield targets
    finally:
        delete_deployments(team)


ChangeMadeBy = Callable[[Targets, Session, Principal], object]


def request_a_deployment(targets: Targets, db: Session, principal: Principal) -> object:
    body = DeploymentCreate(release_id=targets.release_id, environment_id=targets.development_id)
    return deployment_service.request_deployment(db, principal, body)


def cancel_a_request(targets: Targets, db: Session, principal: Principal) -> object:
    return deployment_service.cancel_deployment(db, principal, targets.own_request_id)


def request_a_rollback(targets: Targets, db: Session, principal: Principal) -> object:
    body = RollbackCreate(
        environment_id=targets.production_id,
        release_id=targets.earlier_release_id,
        reason="bad build",
    )
    return rollback_service.request_rollback(db, principal, body)


def change_a_policy(targets: Targets, db: Session, principal: Principal) -> object:
    body = EnvironmentUpdate(policy=EnvironmentPolicyUpdate(require_comment=True))
    return environment_service.update_environment(
        db, principal, targets.development_id, body, allow_private_health_urls=False
    )


def change_the_settings(targets: Targets, db: Session, principal: Principal) -> object:
    body = WorkspaceSettingsUpdate(block_self_approval=True)
    return workspace_service.update_settings(db, principal, body)


def start_the_app_setup(targets: Targets, db: Session, principal: Principal) -> object:
    start_setup(db, principal)
    return None


def register_a_release(targets: Targets, db: Session, principal: Principal) -> object:
    body = ReleaseCreate(
        application_id=targets.application_id,
        version="9.9.9",
        commit_sha="a" * 40,
        image_repository="ghcr.io/octo/app",
        image_digest=digest("a new release"),
    )
    return release_service.register_manual_release(db, principal, body)


def request_a_setup_pr(targets: Targets, db: Session, principal: Principal) -> object:
    settings = Settings(
        _env_file=None,
        env="local",
        site_origin=PUBLIC_ORIGIN,
        database_url=TEST_DATABASE_URL,
        github_oidc_audience=PUBLIC_ORIGIN,
        github_app_slug="releaseguard-dev",
    )
    return setup_pr_service.request_setup_pr(
        db, principal, targets.application_id, SetupPullRequestCreate(), settings
    )


def start_the_github_install(targets: Targets, db: Session, principal: Principal) -> object:
    return integration_service.start_github_install(
        db, principal, "releaseguard-dev", missing_settings=()
    )


def finish_the_github_install(
    targets: Targets, db: Session, principal: Principal, *, installation_id: int | None = None
) -> object:
    """The callback of the installation already linked (it queues a repository sync), unless
    another ``installation_id`` is given."""
    data = GitHubInstallCallback(
        installation_id=installation_id or targets.installation_id,
        code="an-oauth-code",
        state=INSTALL_STATE,
    )
    return integration_service.connect_github(db, principal, data)


def refresh_the_repositories(targets: Targets, db: Session, principal: Principal) -> object:
    integration_service.request_repository_sync(db, principal)
    return None


def disconnect_github(targets: Targets, db: Session, principal: Principal) -> object:
    integration_service.disconnect(db, principal, targets.integration_id)
    return None


def create_an_application(targets: Targets, db: Session, principal: Principal) -> object:
    body = ApplicationCreate(name="Second", repository_owner="octo", repository_name="second")
    return application_service.create_application(db, principal, body)


def update_an_application(targets: Targets, db: Session, principal: Principal) -> object:
    body = ApplicationUpdate(repository_id=targets.repository_id + 1)
    return application_service.update_application(db, principal, targets.application_id, body)


def archive_an_application(targets: Targets, db: Session, principal: Principal) -> object:
    return application_service.archive_application(db, principal, targets.application_id)


def finish_the_app_setup(targets: Targets, db: Session, principal: Principal) -> object:
    github_app_manifest_service.complete_callback(
        db, principal, setup_settings(), "a-manifest-code", targets.manifest_state
    )
    return None


def install_state_hash() -> bytes:
    return hashlib.sha256(INSTALL_STATE.encode()).digest()


def prepare(targets: Targets, principal: Principal) -> None:
    """What the two callbacks spend, bound to the session ``sign_in`` made: an install state and
    a started App setup. Committed before any snapshot. A callback's act must not start either:
    a start checks the role itself, so the callback would go untested."""
    with targets.team.factory() as db:
        expires_at = datetime.now(UTC) + timedelta(minutes=10)
        identity.set_github_install_state(
            db, principal.session_id, install_state_hash(), expires_at
        )
        db.commit()
    with targets.team.factory() as db:
        targets.manifest_state = start_setup(db, principal)


def install_state_is_unused(team: Team, principal: Principal) -> bool:
    """Claims the state and never commits, so it stays as it was."""
    with team.factory() as db:
        return identity.claim_github_install_state(
            db, principal.session_id, install_state_hash(), datetime.now(UTC)
        )


CHANGES_MADE_BY = pytest.mark.parametrize(
    "act",
    [
        request_a_deployment,
        cancel_a_request,
        request_a_rollback,
        change_a_policy,
        change_the_settings,
        start_the_app_setup,
        register_a_release,
        request_a_setup_pr,
        start_the_github_install,
        finish_the_github_install,
        refresh_the_repositories,
        disconnect_github,
        create_an_application,
        update_an_application,
        archive_an_application,
        finish_the_app_setup,
    ],
    ids=[
        "request",
        "cancel",
        "rollback",
        "policy",
        "settings",
        "app-setup",
        "release",
        "setup-pr",
        "install-start",
        "install-callback",
        "refresh",
        "disconnect",
        "app-create",
        "app-update",
        "app-archive",
        "app-setup-callback",
    ],
)


def demote_inviter_to_viewer(team: Team, db: Session) -> None:
    member_service.update_role(db, team.admin, team.inviter.user_id, Role.VIEWER)


LOSSES = pytest.mark.parametrize(
    "lose", [remove_inviter, demote_inviter_to_viewer], ids=["removed", "viewer"]
)


def written_by_the_inviter(targets: Targets) -> dict[str, object]:
    """Everything the changes could write. A membership change writes none of it, except an
    audit row of its own, by the Admin."""
    team = targets.team
    workspace_id = team.workspace_id
    with team.factory() as db:
        deployments = db.execute(
            select(Deployment.id, Deployment.status)
            .where(Deployment.workspace_id == workspace_id)
            .order_by(Deployment.id)
        ).all()
        counts = {
            model.__tablename__: db.scalar(
                select(func.count()).select_from(model).where(model.workspace_id == workspace_id)
            )
            for model in (DeploymentEvent, Job, Release)
        }
        # Rows that change in place, so a count alone would miss it. A registration's
        # ``session_id`` is left out: a removal nulls it.
        rows: dict[str, list[tuple[object, ...]]] = {}
        for name, key, columns in (
            (
                "applications",
                Application.workspace_id,
                (Application.id, Application.name, Application.status, Application.repository_id),
            ),
            (
                "integrations",
                Integration.workspace_id,
                (Integration.id, Integration.status, Integration.oauth_code),
            ),
            (
                "setup_prs",
                SetupPullRequest.workspace_id,
                (SetupPullRequest.id, SetupPullRequest.status, SetupPullRequest.request_count),
            ),
            (
                "registrations",
                GitHubAppRegistration.workspace_id,
                (
                    GitHubAppRegistration.id,
                    GitHubAppRegistration.status,
                    GitHubAppRegistration.code,
                    GitHubAppRegistration.state_hash,
                ),
            ),
        ):
            found = db.execute(select(*columns).where(key == workspace_id).order_by(columns[0]))
            rows[name] = [tuple(row) for row in found]
        audits = db.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.workspace_id == workspace_id, AuditLog.actor_id == team.inviter.user_id
            )
        )
        return {
            "deployments": [tuple(row) for row in deployments],
            "policy": db.get_one(Environment, targets.development_id).policy,
            "settings": db.get_one(Workspace, workspace_id).settings,
            "audits": audits,
            **counts,
            **rows,
        }


@LOSSES
@CHANGES_MADE_BY
def test_change_by_a_member_who_loses_the_right_mid_request_is_forbidden_and_writes_nothing(
    targets: Targets,
    monkeypatch: pytest.MonkeyPatch,
    act: ChangeMadeBy,
    lose: Callable[[Team, Session], None],
) -> None:
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    before = written_by_the_inviter(targets)

    def act_on_a_stale_role(db: Session) -> None:
        # Held in the session, as the request's authentication leaves it.
        membership = identity.get_active_membership(db, team.workspace_id, principal.user_id)
        assert membership is not None
        act(targets, db, principal)

    with Call(team.engine, act_on_a_stale_role) as acting, team.factory() as db:
        commit = hold_commit(db, monkeypatch)
        lose(team, db)
        assert acting.start() == "blocked"
        commit()
        with pytest.raises(ForbiddenError) as refusal:
            acting.result()

    assert refusal.value.code == "forbidden"
    assert written_by_the_inviter(targets) == before


@LOSSES
@CHANGES_MADE_BY
def test_losing_the_right_waits_for_a_change_that_already_holds_the_membership(
    targets: Targets,
    monkeypatch: pytest.MonkeyPatch,
    act: ChangeMadeBy,
    lose: Callable[[Team, Session], None],
) -> None:
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    before = written_by_the_inviter(targets)
    states: list[str] = []

    with Call(team.engine, lambda db: lose(team, db)) as losing, team.factory() as db:
        after_first_call(
            monkeypatch,
            "lock_active",
            lambda: states.append(losing.start()),
            module=members,
        )
        act(targets, db, principal)
        assert states == ["blocked"]
        losing.result()

    assert written_by_the_inviter(targets) != before


def test_admin_demoted_mid_request_cannot_cancel_someone_elses_request(
    targets: Targets, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    before = written_by_the_inviter(targets)
    change_after_the_deployment_is_locked(team, monkeypatch, demote_inviter)

    with team.factory() as db, pytest.raises(NotRequesterError):
        deployment_service.cancel_deployment(db, principal, targets.developers_request_id)

    assert written_by_the_inviter(targets) == before


def test_a_policy_changed_while_the_request_waits_for_a_demotion_still_gates_the_deployment(
    targets: Targets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Developer may still deploy, so the request goes on after the wait: with the policy as it
    is then, not as it was before."""
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    jobs_before = written_by_the_inviter(targets)["jobs"]

    def request(db: Session) -> tuple[str, bool]:
        body = DeploymentCreate(
            release_id=targets.release_id, environment_id=targets.development_id
        )
        deployment = deployment_service.request_deployment(db, principal, body)
        return deployment.status, deployment.policy_snapshot["requires_approval"]

    with Call(team.engine, request) as requesting, team.factory() as db:
        commit = hold_commit(db, monkeypatch)
        demote_inviter(team, db)
        assert requesting.start() == "blocked"
        with team.factory() as other:
            environment = other.get_one(Environment, targets.development_id)
            environment.policy = {**environment.policy, "requires_approval": True}
            other.commit()
        commit()
        assert requesting.result() == ("awaiting_approval", True)

    assert written_by_the_inviter(targets)["jobs"] == jobs_before


def test_install_callback_by_an_admin_demoted_mid_request_leaves_the_state_unused(
    targets: Targets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Demotion only: a removal deletes the session, and the state with it."""
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)

    def callback(db: Session) -> object:
        return finish_the_github_install(targets, db, principal)

    with Call(team.engine, callback) as finishing, team.factory() as db:
        commit = hold_commit(db, monkeypatch)
        demote_inviter(team, db)
        assert finishing.start() == "blocked"
        commit()
        with pytest.raises(ForbiddenError) as refusal:
            finishing.result()

    assert refusal.value.code == "forbidden"
    assert install_state_is_unused(team, principal)


def test_demotion_after_the_install_callback_has_read_the_link_waits_for_it(
    targets: Targets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim doesn't commit on its own, so the membership stays held."""
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    before = written_by_the_inviter(targets)
    states: list[str] = []

    with Call(team.engine, lambda db: demote_inviter(team, db)) as demoting, team.factory() as db:
        after_first_call(
            monkeypatch,
            "get_linked",
            lambda: states.append(demoting.start()),
            module=integration_repository,
        )
        finish_the_github_install(targets, db, principal)
        assert states == ["blocked"]
        demoting.result()

    assert written_by_the_inviter(targets) != before


@pytest.mark.parametrize(
    "end",
    [by_removal, by_logout, by_a_new_login],
    ids=["removed", "logged-out", "logged-in-again"],
)
def test_install_callback_racing_the_end_of_its_session_does_not_deadlock(
    targets: Targets,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Team, Session, str], None],
) -> None:
    team = targets.team
    token, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    states: list[str] = []

    with Call(team.engine, lambda db: end(team, db, token)) as ending, team.factory() as db:
        after_first_call(
            monkeypatch,
            "claim_github_install_state",
            lambda: states.append(ending.start()),
        )
        finish_the_github_install(targets, db, principal)
        ending.result()

    assert states == ["blocked"]


@pytest.mark.parametrize(
    "code", ["integration_exists", "github_not_connected", "installation_unavailable"]
)
def test_install_callback_refused_with_a_conflict_still_uses_up_the_state(
    targets: Targets, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, code: str
) -> None:
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    installation_id = targets.installation_id

    def disconnect_meanwhile() -> None:
        with team.factory() as other:
            integration_service.disconnect(other, team.admin, targets.integration_id)

    if code == "integration_exists":
        installation_id += 1  # another installation than the one linked
    elif code == "installation_unavailable":  # refused by the index, inside the savepoint
        disconnect_meanwhile()
        with team.factory() as other:
            holder = make_workspace(other)
            make_integration(other, holder, installation_id=installation_id)
            other.commit()

        def delete_the_holder() -> None:
            with team.engine.begin() as connection:
                connection.execute(delete(Integration).where(Integration.workspace_id == holder.id))
                connection.execute(delete(Workspace).where(Workspace.id == holder.id))

        request.addfinalizer(delete_the_holder)
    else:
        after_first_call(
            monkeypatch, "get_linked", disconnect_meanwhile, module=integration_repository
        )

    with team.factory() as db, pytest.raises(ConflictError) as refusal:
        finish_the_github_install(targets, db, principal, installation_id=installation_id)

    assert refusal.value.code == code
    assert not install_state_is_unused(team, principal)


@pytest.mark.parametrize("ending", ["active", "invalid", "disconnected"])
def test_install_callback_on_a_pending_link_that_is_settled_meanwhile_stores_no_code(
    targets: Targets, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Only a pending link may hold a code: writing one on a settled link was a 500 that also
    handed the state back."""
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)
    prepare(targets, principal)
    with team.factory() as db:
        integration = db.get_one(Integration, targets.integration_id)
        integration.status = IntegrationStatus.PENDING.value
        db.commit()

    def settle() -> None:
        with team.factory() as other:
            if ending == "disconnected":
                integration_service.disconnect(other, team.admin, targets.integration_id)
                return
            result = (
                InstallationInfo(account_login="octo", permissions={})
                if ending == "active"
                else VerificationRefused.NOT_INSTALLATION_ADMIN
            )
            integration_service.complete_verification(
                other, team.workspace_id, targets.integration_id, result
            )
            other.commit()

    after_first_call(monkeypatch, "get_linked", settle, module=integration_repository)

    with team.factory() as db:
        if ending == "active":
            finish_the_github_install(targets, db, principal)
        else:
            with pytest.raises(ConflictError) as refusal:
                finish_the_github_install(targets, db, principal)
            assert refusal.value.code == "github_not_connected"

    with team.factory() as db:
        settled = db.get_one(Integration, targets.integration_id)
        assert (settled.status, settled.oauth_code) == (ending, None)
    assert not install_state_is_unused(team, principal)


def test_release_waiting_on_a_demotion_is_refused_when_the_application_was_archived_meanwhile(
    targets: Targets, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Developer may still register, so the release goes on after the wait: with the
    application as it is then."""
    team = targets.team
    _, principal = sign_in(team, team.inviter.user_id)

    def register(db: Session) -> object:
        return register_a_release(targets, db, principal)

    with Call(team.engine, register) as registering, team.factory() as db:
        commit = hold_commit(db, monkeypatch)
        demote_inviter(team, db)
        assert registering.start() == "blocked"
        with team.factory() as other:
            application = other.get_one(Application, targets.application_id)
            application.status = ApplicationStatus.ARCHIVED.value
            application.archived_at = datetime.now(UTC)
            other.commit()
        before = written_by_the_inviter(targets)
        commit()
        with pytest.raises(ApplicationArchivedError) as refusal:
            registering.result()

    assert refusal.value.code == "application_archived"
    assert written_by_the_inviter(targets) == before
