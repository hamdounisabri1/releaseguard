"""The dashboard summary. Every total comes from the function behind the list it links to, so a
card and its list can't disagree.
"""

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.errors import UnprocessableError
from app.core.permissions import Capability
from app.models.enums import DeploymentStatus, HealthStatus
from app.repositories import applications as application_repository
from app.repositories import dashboard as repository
from app.schemas.dashboard import (
    DashboardCounts,
    DashboardSummaryOut,
    DeadJobOut,
    MatrixApplication,
    MatrixEnvironment,
)
from app.services import approval_service, deployment_service
from app.services.auth_service import Principal
from app.services.authz import ensure_can
from app.services.deployment_service import DeploymentFilter, DeploymentRow

DEFAULT_RANGE = timedelta(days=30)
RECENT_LIMIT = 10
FAILURES_LIMIT = 5
PENDING_LIMIT = 5
DEAD_JOBS_LIMIT = 10


def summary(
    db: Session,
    principal: Principal,
    *,
    created_from: datetime | None,
    created_to: datetime | None,
    now: datetime,
) -> DashboardSummaryOut:
    """The range (``from`` included, ``to`` excluded; the last 30 days by default) applies to the
    succeeded, failed and unhealthy counts, the success rate and the failures. The rest is the
    state now.
    """
    ensure_can(principal, Capability.VIEW)
    range_to = created_to or now
    try:
        range_from = created_from or range_to - DEFAULT_RANGE
    except OverflowError:
        raise UnprocessableError(
            "The date range is out of bounds.", code="invalid_date_range"
        ) from None
    deployment_service.check_range(range_from, range_to)

    def deployments(filters: DeploymentFilter, limit: int) -> tuple[list[DeploymentRow], int]:
        return deployment_service.list_deployments(db, principal, filters, page=1, page_size=limit)

    def in_range(status: DeploymentStatus, limit: int) -> tuple[list[DeploymentRow], int]:
        return deployments(
            DeploymentFilter(status=status, created_from=range_from, created_to=range_to), limit
        )

    _, succeeded = in_range(DeploymentStatus.SUCCEEDED, 1)
    failed_rows, failed = in_range(DeploymentStatus.FAILED, FAILURES_LIMIT)
    unhealthy_rows, unhealthy = in_range(DeploymentStatus.UNHEALTHY, FAILURES_LIMIT)
    # The order of the deployment list: newest first, then id.
    failures = sorted(
        [*failed_rows, *unhealthy_rows],
        key=lambda row: (-row.deployment.created_at.timestamp(), row.deployment.id),
    )[:FAILURES_LIMIT]
    recent, _ = deployments(DeploymentFilter(), RECENT_LIMIT)

    pending, pending_total = approval_service.list_pending(
        db, principal, page=1, page_size=PENDING_LIMIT, now=now
    )
    _, application_total = application_repository.list_page(
        db, principal.workspace_id, include_archived=False, offset=0, limit=0
    )
    matrix = _matrix(repository.environment_matrix(db, principal.workspace_id))
    dead_jobs, dead_total = repository.dead_jobs(db, principal.workspace_id, DEAD_JOBS_LIMIT)

    decided = succeeded + failed + unhealthy
    return DashboardSummaryOut(
        range_from=range_from,
        range_to=range_to,
        counts=DashboardCounts(
            applications=application_total,
            succeeded=succeeded,
            failed=failed,
            unhealthy=unhealthy,
            pending_approvals=pending_total,
            unhealthy_environments=sum(
                environment.health_status == HealthStatus.UNHEALTHY
                for application in matrix
                for environment in application.environments
            ),
            dead_jobs=dead_total,
        ),
        success_rate=succeeded / decided if decided else None,
        matrix=matrix,
        recent=[deployment_service.deployment_item(row) for row in recent],
        failures=[deployment_service.deployment_item(row) for row in failures],
        pending=pending,
        dead_jobs=[DeadJobOut.model_validate(job) for job in dead_jobs],
    )


def _matrix(rows: list[repository.MatrixRow]) -> list[MatrixApplication]:
    applications: dict[object, MatrixApplication] = {}
    for row in rows:
        application = applications.setdefault(
            row.application_id,
            MatrixApplication(
                application_id=row.application_id,
                application_name=row.application_name,
                environments=[],
            ),
        )
        if row.environment_id is not None:
            application.environments.append(
                MatrixEnvironment.model_validate(
                    {
                        "id": row.environment_id,
                        "environment_type": row.environment_type,
                        "health_status": row.health_status,
                        "current_deployment_id": row.current_deployment_id,
                        "current_version": row.current_version,
                        "current_status": row.current_status,
                    }
                )
            )
    return list(applications.values())
