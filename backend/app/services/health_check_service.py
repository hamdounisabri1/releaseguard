"""Scheduled health checks (SCRUM-68): the sweep that finds environments whose check is due, and
the two short transactions around a check (read what to check, record the result). The request
itself is ``app.core.ssrf.probe``, made by the worker with no transaction open.

Scheduled checks change only ``environments.health_status``, and only after
``failure_threshold`` **consecutive** failures: a single transient failure never flips a healthy
environment. A ``blocked`` result (the SSRF guard refused the URL) counts as a failure.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.core.logging import get_logger
from app.core.permissions import Capability
from app.core.ssrf import ProbeResult
from app.core.verification import VERIFY_CHECK_INTERVAL
from app.models import Environment, HealthCheck
from app.models.enums import (
    ApplicationStatus,
    DeploymentStatus,
    HealthCheckKind,
    HealthCheckOutcome,
    HealthStatus,
)
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.repositories import health_checks as health_check_repository
from app.repositories import run_tracking
from app.schemas.jobs import HealthCheckPayload, JobKind, VerifyDeploymentPayload
from app.services import deployment_service
from app.services.application_service import ApplicationArchivedError
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, found
from app.services.jobs import enqueue

logger = get_logger(__name__)


class HealthUrlMissingError(ConflictError):
    code = "health_url_missing"
    message = "This environment has no health URL to check."


def request_check_now(db: Session, principal: Principal, environment_id: uuid.UUID) -> bool:
    """Queue one ``health.check`` job for the environment now (Admin). Returns whether a job was
    queued (``False``: a ``health.check`` job for the environment, scheduled or not, is already
    pending or running). The environment row is locked, which serializes
    concurrent requests; the worker runs the same job as the scheduled sweep, so the result is a
    ``health_checks`` row and the usual threshold rule.
    """
    return _request_check(db, principal, environment_id, test=False)


def request_test(db: Session, principal: Principal, environment_id: uuid.UUID) -> bool:
    """Queue one **test** check of the environment's health URL (Admin, SCRUM-126). Same refusals
    and the same "one open check" rule as ``request_check_now``, but the worker stores a
    ``kind=test`` row and never touches ``health_status``, ``consecutive_failures`` or
    ``last_checked_at``: a failed test while configuring can't mark an environment unhealthy.
    """
    return _request_check(db, principal, environment_id, test=True)


def _request_check(
    db: Session, principal: Principal, environment_id: uuid.UUID, *, test: bool
) -> bool:
    ensure_can(principal, Capability.CONFIGURE_ENVIRONMENTS)
    environment = found(environment_repository.get(db, principal.workspace_id, environment_id))
    db.refresh(environment, with_for_update=True)
    application = found(
        application_repository.get(db, principal.workspace_id, environment.application_id)
    )
    if application.status == ApplicationStatus.ARCHIVED.value:
        raise ApplicationArchivedError()
    if environment.health_url is None:
        raise HealthUrlMissingError()
    # Like the sweep: never a second probe beside one that is waiting, slow or hanging.
    if run_tracking.environments_with_open_health_check(db, [environment.id]):
        return False
    prefix = f"{JobKind.HEALTH_CHECK}:{environment.id}:{'test' if test else 'now'}:"
    enqueue(
        db,
        principal.workspace_id,
        JobKind.HEALTH_CHECK,
        HealthCheckPayload(environment_id=environment.id, test=test),
        dedupe_key=f"{prefix}{uuid.uuid4().hex}",
        max_attempts=1,
    )
    record_audit(
        db,
        principal.actor,
        "environment.health_test_requested" if test else "environment.health_check_requested",
        AuditTarget("environment", environment.id),
        {},
    )
    db.commit()
    return True


def get_last_test(
    db: Session, principal: Principal, environment_id: uuid.UUID
) -> HealthCheck | None:
    """The environment's newest ``test`` row, or ``None`` (Viewer; another workspace → 404)."""
    ensure_can(principal, Capability.VIEW)
    environment = found(environment_repository.get(db, principal.workspace_id, environment_id))
    return health_check_repository.latest_for_environment(
        db, principal.workspace_id, environment.id, kind=HealthCheckKind.TEST.value
    )


def list_checks(
    db: Session,
    principal: Principal,
    environment_id: uuid.UUID,
    *,
    kind: HealthCheckKind | None,
    deployment_id: uuid.UUID | None,
    limit: int,
) -> Sequence[HealthCheck]:
    """An environment's check history, newest first (Viewer; another workspace → 404). Without
    a ``kind``, scheduled and verification checks only: never ``test`` rows.
    """
    ensure_can(principal, Capability.VIEW)
    environment = found(environment_repository.get(db, principal.workspace_id, environment_id))
    return health_check_repository.list_for_environment(
        db,
        principal.workspace_id,
        environment.id,
        kind=None if kind is None else kind.value,
        deployment_id=deployment_id,
        limit=limit,
    )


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
    _audit_health_change(db, environment, previous)
    return True


def record_test_check(
    db: Session,
    workspace_id: uuid.UUID,
    environment_id: uuid.UUID,
    *,
    url: str,
    result: ProbeResult,
    now: datetime,
) -> bool:
    """Store a test result. Nothing else changes: no ``apply_result``, no health audit, no
    deployment link. Nothing is recorded when the URL changed during the request. Returns
    whether it recorded.
    """
    environment = environment_repository.get(db, workspace_id, environment_id)
    if environment is None:
        return False
    db.refresh(environment, with_for_update=True)
    if environment.health_url != url:
        return False
    row = health_check_repository.add(
        db,
        workspace_id,
        HealthCheck(
            workspace_id=workspace_id,
            environment_id=environment.id,
            deployment_id=None,
            kind=HealthCheckKind.TEST.value,
            outcome=result.outcome,
            checked_at=now,
            http_status=result.http_status,
            response_time_ms=result.response_time_ms,
            error_message=result.error,
        ),
    )
    # Only the latest test is ever shown, so keep at most one row per environment.
    health_check_repository.delete_tests_for_environment(
        db, workspace_id, environment.id, keep_id=row.id
    )
    return True


def _audit_health_change(db: Session, environment: Environment, previous: str) -> None:
    if environment.health_status != previous:
        record_audit(
            db,
            Actor.system(environment.workspace_id),
            "environment.health_changed",
            AuditTarget("environment", environment.id),
            {"from": previous, "to": environment.health_status},
        )


# --- Verification (SCRUM-69) ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VerifyRequest:
    """What one verification check needs (read before the request). ``deadline`` is when the
    whole verification ends: the follow-up jobs carry it.
    """

    url: str
    expected_status: int
    timeout_ms: int
    deadline: datetime


def prepare_verification(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    sequence: int,
    deadline: datetime | None,
    now: datetime,
) -> VerifyRequest | None:
    """The request to make, or ``None`` when there is nothing to verify. Never commits.

    - The deployment isn't Verifying any more: nothing.
    - No health URL on the **first** job (sequence 0, no verification check yet): Succeeded at
      once with ``{"verification": "no_health_url"}`` (nothing could be checked, and the event
      says so).
    - No health URL on a later job: the URL was cleared while verifying, which must not pass a
      failing verification → Unhealthy ``health_url_removed`` (environment ``unhealthy``).
    - ``deadline`` (from the job) is ``None`` on the first job: it is
      ``verify_timeout_seconds`` after the deployment entered Verifying (its newest such event;
      now if there is none), so a delayed job doesn't stretch the window.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != DeploymentStatus.VERIFYING.value:
        return None
    environment = environment_repository.get(db, workspace_id, deployment.environment_id)
    if environment is None:
        return None
    if environment.health_url is None:
        first = sequence == 0 and not health_check_repository.list_for_deployment(
            db, workspace_id, deployment.id, kind=HealthCheckKind.VERIFICATION.value
        )
        if first:
            deployment_service.finish_verification(
                db, deployment, healthy=True, details={"verification": "no_health_url"}, now=now
            )
        else:
            db.refresh(environment, with_for_update=True)
            previous = environment.health_status
            environment.health_status = HealthStatus.UNHEALTHY.value
            deployment_service.finish_verification(
                db, deployment, healthy=False, details={"reason": "health_url_removed"}, now=now
            )
            _audit_health_change(db, environment, previous)
        return None
    if deadline is None:
        entered = deployment_repository.last_entered_at(
            db, workspace_id, deployment.id, DeploymentStatus.VERIFYING
        )
        deadline = min(entered or now, now) + timedelta(seconds=environment.verify_timeout_seconds)
    return VerifyRequest(
        url=environment.health_url,
        expected_status=environment.expected_status,
        timeout_ms=environment.timeout_ms,
        deadline=deadline,
    )


def _trailing(rows: Sequence[HealthCheck], *, passed: bool) -> int:
    """How many of the newest rows, without a break, are passes (or non-passes)."""
    count = 0
    for row in rows:
        if (row.outcome == HealthCheckOutcome.PASS.value) is not passed:
            break
        count += 1
    return count


def record_verification_check(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    url: str,
    result: ProbeResult,
    deadline: datetime,
    sequence: int,
    now: datetime,
) -> str | None:
    """Store the result and decide. When the environment's URL is no longer ``url`` (it changed
    during the request), the result describes the old URL: nothing is recorded or decided and
    only the next check is queued (same ``deadline``). ``verify_successes`` consecutive passes
    → Succeeded;
    ``failure_threshold`` consecutive failures (a ``blocked`` result counts) → Unhealthy; past
    ``deadline`` without either → Unhealthy (``verify_timeout``); otherwise the next check is
    queued ``VERIFY_CHECK_INTERVAL`` later. Returns the deployment's new status (the current
    one while it goes on), or ``None`` when it isn't Verifying any more and nothing was
    recorded. Locks deployment, then environment. Never commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != DeploymentStatus.VERIFYING.value:
        return None
    environment = environment_repository.get(db, workspace_id, deployment.environment_id)
    if environment is None:
        return None
    db.refresh(environment, with_for_update=True)
    if environment.health_url != url:
        _enqueue_next_check(db, deployment.id, workspace_id, deadline, sequence, now)
        return deployment.status
    health_check_repository.add(
        db,
        workspace_id,
        HealthCheck(
            workspace_id=workspace_id,
            environment_id=environment.id,
            deployment_id=deployment.id,
            kind=HealthCheckKind.VERIFICATION.value,
            outcome=result.outcome,
            checked_at=now,
            http_status=result.http_status,
            response_time_ms=result.response_time_ms,
            error_message=result.error,
        ),
    )
    rows = health_check_repository.list_for_deployment(
        db, workspace_id, deployment.id, kind=HealthCheckKind.VERIFICATION.value
    )
    passes = _trailing(rows, passed=True)
    failures = _trailing(rows, passed=False)
    previous = environment.health_status
    environment.last_checked_at = now

    if passes >= environment.verify_successes:
        environment.consecutive_failures = 0
        environment.health_status = HealthStatus.HEALTHY.value
        deployment_service.finish_verification(
            db,
            deployment,
            healthy=True,
            details={"verification": "passed", "checks": len(rows)},
            now=now,
        )
    elif failures >= environment.failure_threshold or now >= deadline:
        reason = (
            "failure_threshold" if failures >= environment.failure_threshold else "verify_timeout"
        )
        # Scheduled checks carry on from the same count (it is 0 after a trailing pass).
        environment.consecutive_failures = failures
        environment.health_status = HealthStatus.UNHEALTHY.value
        deployment_service.finish_verification(
            db, deployment, healthy=False, details={"reason": reason, "checks": len(rows)}, now=now
        )
    else:
        _enqueue_next_check(db, deployment.id, workspace_id, deadline, sequence, now)
    _audit_health_change(db, environment, previous)
    return deployment.status


def _enqueue_next_check(
    db: Session,
    deployment_id: uuid.UUID,
    workspace_id: uuid.UUID,
    deadline: datetime,
    sequence: int,
    now: datetime,
) -> None:
    enqueue(
        db,
        workspace_id,
        JobKind.VERIFY_DEPLOYMENT,
        VerifyDeploymentPayload(
            deployment_id=deployment_id, deadline=deadline, sequence=sequence + 1
        ),
        dedupe_key=f"{JobKind.VERIFY_DEPLOYMENT}:{deployment_id}:{sequence + 1}",
        run_after=now + VERIFY_CHECK_INTERVAL,
    )
