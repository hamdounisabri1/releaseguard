"""Deployments and their event timeline, always scoped to one workspace.

Only ``deployment_service`` writes here: it alone changes ``deployments.status``.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Row, Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.models import Application, Deployment, DeploymentEvent, Environment, Release, User
from app.models.enums import DeploymentStatus, OperationType


def add(db: Session, workspace_id: uuid.UUID, deployment: Deployment) -> Deployment:
    if deployment.workspace_id != workspace_id:
        raise ValueError("deployment belongs to another workspace")
    db.add(deployment)
    db.flush()
    return deployment


def get(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> Deployment | None:
    return db.scalar(
        select(Deployment).where(
            Deployment.workspace_id == workspace_id, Deployment.id == deployment_id
        )
    )


def get_by_idempotency_key(db: Session, workspace_id: uuid.UUID, key: str) -> Deployment | None:
    return db.scalar(
        select(Deployment).where(
            Deployment.workspace_id == workspace_id, Deployment.idempotency_key == key
        )
    )


def get_for_update(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> Deployment | None:
    """Like ``get``, holding a row lock until the transaction ends: every transition reads the
    current status under this lock, so two writers (webhook and reconcile job) can't both move it.
    """
    return db.scalar(
        select(Deployment)
        .where(Deployment.workspace_id == workspace_id, Deployment.id == deployment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def add_event(db: Session, workspace_id: uuid.UUID, event: DeploymentEvent) -> DeploymentEvent:
    if event.workspace_id != workspace_id:
        raise ValueError("event belongs to another workspace")
    db.add(event)
    db.flush()
    return event


def has_succeeded(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID, environment_id: uuid.UUID
) -> bool:
    """Whether the release has a Succeeded deployment in the environment (promotion evidence)."""
    return (
        db.scalar(
            select(Deployment.id)
            .where(
                Deployment.workspace_id == workspace_id,
                Deployment.release_id == release_id,
                Deployment.environment_id == environment_id,
                Deployment.status == DeploymentStatus.SUCCEEDED.value,
            )
            .limit(1)
        )
        is not None
    )


@dataclass(frozen=True, slots=True)
class RollbackCandidateRow:
    """A release that succeeded in an environment, with its newest such deployment."""

    release: Release
    last_succeeded_at: datetime
    deployment_id: uuid.UUID


def rollback_candidates(
    db: Session,
    workspace_id: uuid.UUID,
    environment_id: uuid.UUID,
    exclude_release_id: uuid.UUID | None,
    limit: int,
) -> list[RollbackCandidateRow]:
    """Releases with a Succeeded deployment in the environment (except ``exclude_release_id``),
    each with its newest success, newest success first, at most ``limit``.
    """
    succeeded_at = func.coalesce(Deployment.finished_at, Deployment.created_at)
    newest = (
        select(
            Deployment.release_id.label("release_id"),
            Deployment.id.label("deployment_id"),
            succeeded_at.label("succeeded_at"),
        )
        .where(
            Deployment.workspace_id == workspace_id,
            Deployment.environment_id == environment_id,
            Deployment.status == DeploymentStatus.SUCCEEDED.value,
        )
        .ext(distinct_on(Deployment.release_id))
        .order_by(Deployment.release_id, succeeded_at.desc(), Deployment.id)
        .subquery()
    )
    query = (
        select(Release, newest.c.succeeded_at, newest.c.deployment_id)
        .join(newest, newest.c.release_id == Release.id)
        .where(Release.workspace_id == workspace_id)
    )
    if exclude_release_id is not None:
        query = query.where(Release.id != exclude_release_id)
    rows = db.execute(query.order_by(newest.c.succeeded_at.desc(), Release.id).limit(limit)).all()
    return [RollbackCandidateRow(release, at, deployment_id) for release, at, deployment_id in rows]


def decidable_rollback_id(
    db: Session,
    workspace_id: uuid.UUID,
    environment_id: uuid.UUID,
    current_deployment_id: uuid.UUID | None,
    now: datetime,
) -> uuid.UUID | None:
    """A rollback of the environment that is waiting for approval and can still be decided: not
    past its expiry and not stale (its base is still the current deployment), as in the inbox.
    """
    return db.scalar(
        select(Deployment.id)
        .where(
            Deployment.workspace_id == workspace_id,
            Deployment.environment_id == environment_id,
            Deployment.operation_type == OperationType.ROLLBACK.value,
            Deployment.status == DeploymentStatus.AWAITING_APPROVAL.value,
            Deployment.approval_expires_at > now,
            Deployment.base_deployment_id.is_not_distinct_from(current_deployment_id),
        )
        .order_by(Deployment.created_at)
        .limit(1)
    )


def has_succeeded_for_application(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID
) -> bool:
    """Whether any deployment of the application's releases ever Succeeded."""
    return (
        db.scalar(
            select(Deployment.id)
            .join(
                Release,
                (Release.id == Deployment.release_id)
                & (Release.workspace_id == Deployment.workspace_id),
            )
            .where(
                Deployment.workspace_id == workspace_id,
                Release.application_id == application_id,
                Deployment.status == DeploymentStatus.SUCCEEDED.value,
            )
            .limit(1)
        )
        is not None
    )


def latest_for_application(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID
) -> Deployment | None:
    """The application's newest deployment, whatever its environment and status."""
    return db.scalar(
        select(Deployment)
        .join(
            Release,
            (Release.id == Deployment.release_id)
            & (Release.workspace_id == Deployment.workspace_id),
        )
        .where(Deployment.workspace_id == workspace_id, Release.application_id == application_id)
        .order_by(Deployment.created_at.desc(), Deployment.id)
        .limit(1)
    )


@dataclass(frozen=True, slots=True)
class DeploymentRow:
    """A deployment with its application, environment type and release version."""

    deployment: Deployment
    application_id: uuid.UUID
    application_name: str
    environment_type: str
    release_version: str
    requested_by_name: str | None
    """None when the policy made the deployment (auto-deploy), with no requester."""


@dataclass(frozen=True, slots=True)
class DeploymentFilter:
    """Optional narrowing of the history. The date range on `created_at` is half-open:
    `created_from` is included, `created_to` is not.
    """

    environment_type: str | None = None
    actor_id: uuid.UUID | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    application_id: uuid.UUID | None = None
    environment_id: uuid.UUID | None = None
    release_id: uuid.UUID | None = None
    status: DeploymentStatus | None = None
    rollback_of_deployment_id: uuid.UUID | None = None


_Context = Select[Deployment, uuid.UUID, str, str, str, str]


def _with_context(workspace_id: uuid.UUID) -> _Context:
    """Deployments joined to their release, environment and application, every table held to
    the one workspace, plus the requester's name (users have no workspace: it is reached only
    through this workspace's deployment).
    """
    return (
        select(
            Deployment,
            Application.id,
            Application.name,
            Environment.environment_type,
            Release.version,
            User.display_name,
        )
        .join(
            Release,
            (Release.id == Deployment.release_id) & (Release.workspace_id == workspace_id),
        )
        .join(
            Environment,
            (Environment.id == Deployment.environment_id)
            & (Environment.workspace_id == workspace_id),
        )
        .join(
            Application,
            (Application.id == Release.application_id) & (Application.workspace_id == workspace_id),
        )
        .outerjoin(User, User.id == Deployment.requested_by)
        .where(Deployment.workspace_id == workspace_id)
    )


def _row(row: Row[Deployment, uuid.UUID, str, str, str, str]) -> DeploymentRow:
    return DeploymentRow(*row)


def get_with_context(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> DeploymentRow | None:
    row = db.execute(_with_context(workspace_id).where(Deployment.id == deployment_id)).first()
    return _row(row) if row else None


def list_page(
    db: Session, workspace_id: uuid.UUID, filters: DeploymentFilter, *, offset: int, limit: int
) -> tuple[list[DeploymentRow], int]:
    """One page, newest first, plus the total count. A filter naming another workspace's
    resource matches nothing.
    """
    query = _with_context(workspace_id)
    if filters.environment_type is not None:
        query = query.where(Environment.environment_type == filters.environment_type)
    if filters.actor_id is not None:
        query = query.where(Deployment.requested_by == filters.actor_id)
    if filters.created_from is not None:
        query = query.where(Deployment.created_at >= filters.created_from)
    if filters.created_to is not None:
        query = query.where(Deployment.created_at < filters.created_to)
    if filters.application_id is not None:
        query = query.where(Release.application_id == filters.application_id)
    if filters.environment_id is not None:
        query = query.where(Deployment.environment_id == filters.environment_id)
    if filters.release_id is not None:
        query = query.where(Deployment.release_id == filters.release_id)
    if filters.status is not None:
        query = query.where(Deployment.status == filters.status.value)
    if filters.rollback_of_deployment_id is not None:
        query = query.where(
            Deployment.rollback_of_deployment_id == filters.rollback_of_deployment_id
        )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(Deployment.created_at.desc(), Deployment.id).offset(offset).limit(limit)
    ).all()
    return [_row(row) for row in rows], total


def last_entered_at(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, status: DeploymentStatus
) -> datetime | None:
    """When the deployment last moved into ``status`` (its newest such event), or ``None``."""
    return db.scalar(
        select(func.max(DeploymentEvent.created_at)).where(
            DeploymentEvent.workspace_id == workspace_id,
            DeploymentEvent.deployment_id == deployment_id,
            DeploymentEvent.to_status == status.value,
        )
    )


def list_events(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> Sequence[tuple[DeploymentEvent, str | None]]:
    """The deployment's events with each actor's display name, oldest first by time (events of
    one transaction share a timestamp; the service orders those).
    """
    rows = db.execute(
        select(DeploymentEvent, User.display_name)
        .outerjoin(User, User.id == DeploymentEvent.actor_id)
        .where(
            DeploymentEvent.workspace_id == workspace_id,
            DeploymentEvent.deployment_id == deployment_id,
        )
        .order_by(DeploymentEvent.created_at)
    ).all()
    return [(event, actor_name) for event, actor_name in rows]
