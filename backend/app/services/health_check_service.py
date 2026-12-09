"""Scheduled health checks (SCRUM-68): the sweep that finds environments whose check is due, and
the two short transactions around a check (read what to check, record the result). The request
itself is ``app.core.ssrf.probe``, made by the worker with no transaction open.

Scheduled checks change only ``environments.health_status``, and only after
``failure_threshold`` **consecutive** failures: a single transient failure never flips a healthy
environment. A ``blocked`` result (the SSRF guard refused the URL) counts as a failure.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.ssrf import ProbeResult
from app.models import Environment, HealthCheck
from app.models.enums import (
    ApplicationStatus,
    HealthCheckKind,
    HealthCheckOutcome,
    HealthStatus,
)
from app.repositories import applications as application_repository
from app.repositories import environments as environment_repository
from app.repositories import health_checks as health_check_repository
from app.repositories import run_tracking
from app.schemas.jobs import HealthCheckPayload, JobKind
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.jobs import enqueue

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class CheckRequest:
    """What one check needs, read before the request (the URL is re-compared when recording)."""

    url: str
    expected_status: int
    timeout_ms: int


def schedule_due_checks(db: Session, now: datetime) -> int:
    """Enqueue one ``health.check`` job for each environment whose check is due and move its
    ``next_check_at`` one interval on. An environment whose previous job is still pending or
    running gets none (a hanging URL must not grow the queue); its ``next_check_at`` still moves.
    The dedupe key has one slot per second, so overlapping sweeps can't queue a second job for
    the same moment. Returns how many were enqueued.
    """
    enqueued = 0
    due = run_tracking.claim_due_environments(db, now=now)
    busy = run_tracking.environments_with_open_health_check(db, [e.id for e in due])
    for environment in due:
        environment.next_check_at = now + timedelta(seconds=environment.check_interval_seconds)
        if environment.id in busy:
            continue
        job_id = enqueue(
            db,
            environment.workspace_id,
            JobKind.HEALTH_CHECK,
            HealthCheckPayload(environment_id=environment.id),
            dedupe_key=f"{JobKind.HEALTH_CHECK}:{environment.id}:{int(now.timestamp())}",
            max_attempts=1,
        )
        enqueued += job_id is not None
    if enqueued:
        logger.info("health checks enqueued", count=enqueued)
    return enqueued


def prepare_check(
    db: Session, workspace_id: uuid.UUID, environment_id: uuid.UUID
) -> CheckRequest | None:
    """The request to make, or ``None`` when there is nothing to check any more (no URL, the
    environment is gone or its application archived).
    """
    environment = environment_repository.get(db, workspace_id, environment_id)
    if environment is None or environment.health_url is None:
        return None
    application = application_repository.get(db, workspace_id, environment.application_id)
    if application is None or application.status == ApplicationStatus.ARCHIVED.value:
        return None
    return CheckRequest(
        url=environment.health_url,
        expected_status=environment.expected_status,
        timeout_ms=environment.timeout_ms,
    )


def apply_result(environment: Environment, passed: bool, now: datetime) -> str:
    """Fold one result into the environment (caller holds its row lock). A pass resets the
    failure count and makes it healthy; a failure adds one and makes it unhealthy only once the
    count reaches ``failure_threshold``. Returns the previous ``health_status``.
    """
    previous = environment.health_status
    if passed:
        environment.consecutive_failures = 0
        environment.health_status = HealthStatus.HEALTHY.value
    else:
        environment.consecutive_failures += 1
        if environment.consecutive_failures >= environment.failure_threshold:
            environment.health_status = HealthStatus.UNHEALTHY.value
    environment.last_checked_at = now
    return previous


def record_scheduled_check(
    db: Session,
    workspace_id: uuid.UUID,
    environment_id: uuid.UUID,
    *,
    url: str,
    result: ProbeResult,
    now: datetime,
) -> bool:
    """Store the result and update the environment under its row lock. Nothing is recorded when
    the URL changed during the request (the result describes the old URL). Audits
    ``environment.health_changed`` when ``health_status`` changed. Returns whether it recorded.
    """
    environment = environment_repository.get(db, workspace_id, environment_id)
    if environment is None:
        return False
    db.refresh(environment, with_for_update=True)
    if environment.health_url != url:
        return False
    health_check_repository.add(
        db,
        workspace_id,
        HealthCheck(
            workspace_id=workspace_id,
            environment_id=environment.id,
            deployment_id=environment.current_deployment_id,
            kind=HealthCheckKind.SCHEDULED.value,
            outcome=result.outcome,
            checked_at=now,
            http_status=result.http_status,
            response_time_ms=result.response_time_ms,
            error_message=result.error,
        ),
    )
    previous = apply_result(environment, result.outcome == HealthCheckOutcome.PASS.value, now)
    if environment.health_status != previous:
        record_audit(
            db,
            Actor.system(workspace_id),
            "environment.health_changed",
            AuditTarget("environment", environment.id),
            {"from": previous, "to": environment.health_status},
        )
    return True
