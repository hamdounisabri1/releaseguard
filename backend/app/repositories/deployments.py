"""Deployments and their event timeline, always scoped to one workspace.

Only ``deployment_service`` writes here: it alone changes ``deployments.status``.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deployment, DeploymentEvent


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
