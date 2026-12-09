"""Deployments and their event timeline, always scoped to one workspace.

Only ``deployment_service`` writes here: it alone changes ``deployments.status``.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Row, Select, func, select
from sqlalchemy.orm import Session

from app.models import Application, Deployment, DeploymentEvent, Environment, Release, User
from app.models.enums import DeploymentStatus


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


@dataclass(frozen=True, slots=True)
class DeploymentFilter:
    application_id: uuid.UUID | None = None
    environment_id: uuid.UUID | None = None
    release_id: uuid.UUID | None = None
    status: DeploymentStatus | None = None


_Context = Select[Deployment, uuid.UUID, str, str, str]


def _with_context(workspace_id: uuid.UUID) -> _Context:
    """Deployments joined to their release, environment and application, every table held to
    the one workspace.
    """
    return (
        select(
            Deployment,
            Application.id,
            Application.name,
            Environment.environment_type,
            Release.version,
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
        .where(Deployment.workspace_id == workspace_id)
    )


def _row(row: Row[Deployment, uuid.UUID, str, str, str]) -> DeploymentRow:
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
    if filters.application_id is not None:
        query = query.where(Release.application_id == filters.application_id)
    if filters.environment_id is not None:
        query = query.where(Deployment.environment_id == filters.environment_id)
    if filters.release_id is not None:
        query = query.where(Deployment.release_id == filters.release_id)
    if filters.status is not None:
        query = query.where(Deployment.status == filters.status.value)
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
