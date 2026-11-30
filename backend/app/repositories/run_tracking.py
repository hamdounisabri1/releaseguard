"""Lookups for tracking GitHub runs: webhook intake and the reconcile sweep.

Not scoped to one workspace: a webhook delivery arrives before its workspace is known (the run's
``run-name`` names the deployment, and the deployment row names the workspace), and the reconcile
sweep serves every workspace. ``tests/test_scoping.py`` lists the exemption. Every write after
the lookup goes through the scoped repositories with the deployment's own ``workspace_id``.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Deployment, DeploymentEvent, WebhookDelivery
from app.models.enums import DeploymentStatus


def record_delivery(db: Session, delivery_id: str, event: str) -> bool:
    """Record a delivery; ``False`` when it was received before (``X-GitHub-Delivery``)."""
    inserted = db.scalar(
        insert(WebhookDelivery)
        .values(delivery_id=delivery_id, event=event)
        .on_conflict_do_nothing(index_elements=[WebhookDelivery.delivery_id])
        .returning(WebhookDelivery.delivery_id)
    )
    return inserted is not None


def finish_delivery(db: Session, delivery_id: str, outcome: str, now: datetime) -> None:
    delivery = db.get(WebhookDelivery, delivery_id)
    if delivery is not None:
        delivery.outcome = outcome
        delivery.processed_at = now


def get_deployment_for_update(db: Session, deployment_id: uuid.UUID) -> Deployment | None:
    return db.scalar(
        select(Deployment)
        .where(Deployment.id == deployment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def list_stuck_deploying(
    db: Session, *, quiet_since: datetime, limit: int = 100
) -> Sequence[Deployment]:
    """Deploying deployments with no event since ``quiet_since`` (a webhook may be lost)."""
    last_event = func.coalesce(
        select(func.max(DeploymentEvent.created_at))
        .where(DeploymentEvent.deployment_id == Deployment.id)
        .scalar_subquery(),
        Deployment.dispatched_at,
        Deployment.created_at,
    )
    return db.scalars(
        select(Deployment)
        .where(
            Deployment.status == DeploymentStatus.DEPLOYING.value,
            last_event < quiet_since,
        )
        .order_by(Deployment.dispatched_at)
        .limit(limit)
    ).all()


def list_overdue_deploying(
    db: Session, *, dispatched_before: datetime, limit: int = 100
) -> Sequence[Deployment]:
    """Deploying deployments dispatched before ``dispatched_before`` (the deploy timeout)."""
    return db.scalars(
        select(Deployment)
        .where(
            Deployment.status == DeploymentStatus.DEPLOYING.value,
            func.coalesce(Deployment.dispatched_at, Deployment.created_at) < dispatched_before,
        )
        .order_by(Deployment.dispatched_at)
        .limit(limit)
    ).all()
