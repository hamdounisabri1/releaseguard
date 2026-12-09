"""Lookups for tracking GitHub runs: webhook intake and the reconcile, approval expiry, setup
pull request refresh and due health check sweeps.

Not scoped to one workspace: a webhook delivery arrives before its workspace is known (the run's
``run-name`` names the deployment, and the deployment row names the workspace), and the reconcile
and expiry sweeps serve every workspace. ``tests/test_scoping.py`` lists the exemption. Every
write after the lookup goes through the scoped repositories with the deployment's own
``workspace_id``.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import (
    Application,
    Deployment,
    DeploymentEvent,
    Environment,
    HealthCheck,
    Integration,
    Job,
    SetupPullRequest,
    WebhookDelivery,
)
from app.models.enums import (
    ApplicationStatus,
    DeploymentStatus,
    HealthCheckKind,
    IntegrationProvider,
    IntegrationStatus,
    JobStatus,
    PullRequestState,
    SetupPullRequestStatus,
)


def purge_scheduled_health_checks(db: Session, *, before: datetime) -> int:
    """Delete scheduled health checks checked before ``before``, in every workspace; returns how
    many. Verification rows are never touched (the evidence for a deployment's final status; a
    trigger refuses to delete them too).
    """
    result = db.execute(
        delete(HealthCheck).where(
            HealthCheck.kind == HealthCheckKind.SCHEDULED.value,
            HealthCheck.checked_at < before,
        )
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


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


def list_expired_approvals(db: Session, *, now: datetime, limit: int = 100) -> Sequence[Deployment]:
    """Deployments Awaiting approval whose ``approval_expires_at`` has passed (the expiry sweep),
    longest overdue first.
    """
    return db.scalars(
        select(Deployment)
        .where(
            Deployment.status == DeploymentStatus.AWAITING_APPROVAL.value,
            Deployment.approval_expires_at <= now,
        )
        .order_by(Deployment.approval_expires_at)
        .limit(limit)
    ).all()


def claim_due_environments(
    db: Session, *, now: datetime, limit: int = 100
) -> Sequence[Environment]:
    """Environments of an active application with a health URL whose scheduled check is due
    (``next_check_at`` unset or passed), oldest first, locked ``SKIP LOCKED`` so overlapping
    sweeps never take the same row. The caller moves ``next_check_at`` forward.
    """
    return db.scalars(
        select(Environment)
        .join(
            Application,
            and_(
                Application.id == Environment.application_id,
                Application.workspace_id == Environment.workspace_id,
            ),
        )
        .where(
            Environment.health_url.is_not(None),
            or_(Environment.next_check_at.is_(None), Environment.next_check_at <= now),
            Application.status == ApplicationStatus.ACTIVE.value,
        )
        .order_by(Environment.next_check_at.asc().nulls_first(), Environment.id)
        .limit(limit)
        .with_for_update(of=Environment, skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()


def environments_with_open_health_check(
    db: Session, environment_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """The ids among ``environment_ids`` that still have a ``health.check`` job pending or
    running, so the sweep doesn't queue another behind a probe that is slow or hanging.
    """
    if not environment_ids:
        return set()
    target = Job.payload["environment_id"].astext
    rows = db.scalars(
        select(target).where(
            Job.kind == "health.check",
            Job.status.in_([JobStatus.PENDING.value, JobStatus.RUNNING.value]),
            target.in_([str(i) for i in environment_ids]),
        )
    )
    return {uuid.UUID(row) for row in rows}


def list_open_setup_pull_requests(db: Session, *, limit: int = 200) -> Sequence[SetupPullRequest]:
    """Setup pull requests opened and last seen open, in a workspace with an active GitHub
    installation, for an application that is not archived and has a ``repository_id``: the
    refresh sweep asks GitHub whether they were merged or closed since. Oldest check first
    (never checked: first). A row the job couldn't read is stamped ``pr_checked_at`` so it
    falls behind the others instead of starving them.
    """
    return db.scalars(
        select(SetupPullRequest)
        .join(
            Application,
            and_(
                Application.id == SetupPullRequest.application_id,
                Application.workspace_id == SetupPullRequest.workspace_id,
            ),
        )
        .where(
            SetupPullRequest.status == SetupPullRequestStatus.OPENED.value,
            SetupPullRequest.pr_state == PullRequestState.OPEN.value,
            Application.status != ApplicationStatus.ARCHIVED.value,
            Application.repository_id.is_not(None),
            exists().where(
                Integration.workspace_id == SetupPullRequest.workspace_id,
                Integration.provider == IntegrationProvider.GITHUB.value,
                Integration.status == IntegrationStatus.ACTIVE.value,
            ),
        )
        .order_by(SetupPullRequest.pr_checked_at.asc().nulls_first(), SetupPullRequest.id)
        .limit(limit)
    ).all()
