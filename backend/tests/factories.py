"""Plain builders for test data. Each one adds rows to the given session and flushes."""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from sqlalchemy.orm import Session

from app.core.passwords import hash_password
from app.core.permissions import Role
from app.models import (
    Application,
    Deployment,
    Environment,
    Integration,
    Release,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import (
    DeploymentStatus,
    EnvironmentType,
    IntegrationStatus,
    OperationType,
    ReleaseSource,
)
from app.schemas.environments import EnvironmentPolicy

DEFAULT_PASSWORD = "correct horse battery staple"  # noqa: S105 (test fixture)


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


def make_workspace(db: Session, *, slug: str | None = None) -> Workspace:
    slug = slug or f"ws-{_suffix()}"
    workspace = Workspace(name=slug.title(), slug=slug)
    db.add(workspace)
    db.flush()
    return workspace


@lru_cache(maxsize=1)
def default_password_hash() -> str:
    """argon2id is slow on purpose; hash the shared test password once per run."""
    return hash_password(DEFAULT_PASSWORD)


def make_user(db: Session, *, email: str | None = None, status: str = "active") -> User:
    user = User(
        email=email or f"user-{_suffix()}@example.com",
        display_name="Test User",
        password_hash=default_password_hash(),
        status=status,
    )
    db.add(user)
    db.flush()
    return user


def make_member(db: Session, workspace: Workspace, user: User, role: Role) -> WorkspaceMember:
    member = WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=role.value)
    db.add(member)
    db.flush()
    return member


def make_workspace_user(db: Session, workspace: Workspace, role: Role) -> User:
    """A user with an active membership in ``workspace``."""
    user = make_user(db)
    make_member(db, workspace, user, role)
    return user


def make_application(db: Session, workspace: Workspace, *, name: str = "TaskFlow") -> Application:
    application = Application(
        workspace_id=workspace.id,
        name=name,
        repository_owner="octo",
        repository_name=f"repo-{_suffix()}",
    )
    db.add(application)
    db.flush()
    return application


def make_environment(
    db: Session,
    application: Application,
    environment_type: EnvironmentType = EnvironmentType.DEVELOPMENT,
) -> Environment:
    environment = Environment(
        workspace_id=application.workspace_id,
        application_id=application.id,
        environment_type=environment_type.value,
    )
    db.add(environment)
    db.flush()
    return environment


def digest(seed: str = "") -> str:
    """A well-formed ``sha256:`` image digest, distinct per seed."""
    return "sha256:" + hashlib.sha256(seed.encode() or uuid.uuid4().bytes).hexdigest()


def make_release(
    db: Session,
    application: Application,
    *,
    version: str | None = None,
    image_digest: str | None = None,
    source: ReleaseSource = ReleaseSource.MANUAL,
) -> Release:
    release = Release(
        workspace_id=application.workspace_id,
        application_id=application.id,
        version=version or f"1.0.{uuid.uuid4().int % 100_000}",
        commit_sha=hashlib.sha1(uuid.uuid4().bytes).hexdigest(),  # noqa: S324 (fake commit)
        image_repository="ghcr.io/octo/taskflow",
        image_digest=image_digest or digest(),
        source=source.value,
    )
    db.add(release)
    db.flush()
    return release


def make_deployment(
    db: Session,
    release: Release,
    environment: Environment,
    status: DeploymentStatus = DeploymentStatus.QUEUED,
) -> Deployment:
    deployment = Deployment(
        workspace_id=release.workspace_id,
        release_id=release.id,
        environment_id=environment.id,
        operation_type=OperationType.DEPLOY.value,
        status=status.value,
    )
    db.add(deployment)
    db.flush()
    return deployment


def make_approval_request(
    db: Session,
    release: Release,
    environment: Environment,
    *,
    requested_by: User | None = None,
    min_approvals: int = 1,
    require_comment: bool = False,
    expires_at: datetime | None = None,
    base_deployment_id: uuid.UUID | None = None,
    promote_from: Environment | None = None,
) -> Deployment:
    """A deployment Awaiting approval, with the policy frozen onto it as the service does."""
    policy = EnvironmentPolicy(
        requires_approval=True,
        min_approvals=min_approvals,
        require_comment=require_comment,
        promote_from_environment_id=promote_from.id if promote_from else None,
    )
    deployment = Deployment(
        workspace_id=release.workspace_id,
        release_id=release.id,
        environment_id=environment.id,
        operation_type=OperationType.DEPLOY.value,
        status=DeploymentStatus.AWAITING_APPROVAL.value,
        requested_by=requested_by.id if requested_by else None,
        policy_snapshot=policy.model_dump(mode="json"),
        approval_expires_at=expires_at or datetime.now(UTC) + timedelta(hours=24),
        base_deployment_id=base_deployment_id,
    )
    db.add(deployment)
    db.flush()
    return deployment


def make_integration(
    db: Session,
    workspace: Workspace,
    *,
    installation_id: int | None = None,
    status: IntegrationStatus = IntegrationStatus.ACTIVE,
    account_login: str = "octo",
) -> Integration:
    integration = Integration(
        workspace_id=workspace.id,
        installation_id=installation_id or uuid.uuid4().int % 10**9 + 1,
        status=status.value,
        # Set once the worker verified it (the owner make_application uses).
        account_login=None if status is IntegrationStatus.PENDING else account_login,
    )
    db.add(integration)
    db.flush()
    return integration


@dataclass(frozen=True)
class Pipeline:
    """A deployable setup: workspace, active GitHub installation, application bound to a
    repository id, its development environment and one release.
    """

    workspace: Workspace
    integration: Integration | None
    application: Application
    environment: Environment
    release: Release


def make_pipeline(
    db: Session,
    *,
    integration_status: IntegrationStatus | None = IntegrationStatus.ACTIVE,
    environment_type: EnvironmentType = EnvironmentType.DEVELOPMENT,
) -> Pipeline:
    workspace = make_workspace(db)
    integration = (
        make_integration(db, workspace, status=integration_status) if integration_status else None
    )
    application = make_application(db, workspace)
    application.repository_id = uuid.uuid4().int % 10**9 + 1
    db.flush()
    return Pipeline(
        workspace=workspace,
        integration=integration,
        application=application,
        environment=make_environment(db, application, environment_type),
        release=make_release(db, application),
    )


def make_standard_environments(
    db: Session, application: Application
) -> dict[EnvironmentType, Environment]:
    """Development, staging and production with the default policies a new application gets
    (development auto-deploys; staging promotes from development; production needs approval).
    """
    from app.services.application_service import default_environments

    environments = default_environments(application)
    db.add_all(environments)
    db.flush()
    return {EnvironmentType(e.environment_type): e for e in environments}
