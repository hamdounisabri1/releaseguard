"""Periodic sweeps run by the worker loop (ADR-0004). Each one is idempotent.

Sprint 2 ships ``retention``, ``reconcile_runs``, ``deploy_timeouts`` and
``refresh_setup_prs``; Sprint 3 adds ``expire_approvals`` (Awaiting approval past its
``approval_expires_at`` → Expired); Sprint 4 adds ``health_checks_due`` (an environment whose
``next_check_at`` has passed gets a ``health.check`` job, SCRUM-68).
"""

from datetime import datetime, timedelta
from functools import partial

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.repositories import job_queue, run_tracking, system_status
from app.schemas.jobs import DeploymentJobPayload, JobKind, RefreshSetupPullRequestPayload
from app.services import deployment_service, health_check_service
from app.services.jobs import enqueue
from app.worker.runner import Sweep

logger = get_logger(__name__)

DONE_JOB_RETENTION = timedelta(days=7)
SCHEDULED_CHECK_RETENTION = timedelta(days=14)
HEARTBEAT_RETENTION = timedelta(days=1)
RECONCILE_INTERVAL = timedelta(seconds=60)
SETUP_PR_REFRESH_INTERVAL = timedelta(minutes=5)
HEALTH_CHECKS_DUE_INTERVAL = timedelta(seconds=5)


def retention(db: Session, now: datetime) -> None:
    """Delete ``done`` jobs older than 7 days (dead jobs stay for inspection) and scheduled
    health checks older than 14 days, and worker heartbeats not seen for a day. Verification
    checks, deployment events and audit entries are never deleted.
    """
    beats = system_status.prune_heartbeats(db, before=now - HEARTBEAT_RETENTION)
    if beats:
        logger.info("retention purged worker heartbeats", count=beats)
    purged = job_queue.purge_done(db, before=now - DONE_JOB_RETENTION)
    if purged:
        logger.info("retention purged done jobs", count=purged)
    checks = run_tracking.purge_scheduled_health_checks(db, before=now - SCHEDULED_CHECK_RETENTION)
    if checks:
        logger.info("retention purged scheduled health checks", count=checks)


def reconcile_runs(db: Session, now: datetime, *, quiet_after: timedelta) -> int:
    """Enqueue a ``deployment.reconcile_run`` job for each Deploying deployment with no event
    for ``quiet_after`` (its webhook may be lost). The dedupe key has one slot per
    ``quiet_after`` window, so a deployment gets at most one check per window. Returns how many
    were enqueued.
    """
    window = int(now.timestamp() // quiet_after.total_seconds())
    enqueued = 0
    for deployment in run_tracking.list_stuck_deploying(db, quiet_since=now - quiet_after):
        job_id = enqueue(
            db,
            deployment.workspace_id,
            JobKind.RECONCILE_RUN,
            DeploymentJobPayload(deployment_id=deployment.id),
            dedupe_key=f"{JobKind.RECONCILE_RUN}:{deployment.id}:{window}",
            max_attempts=3,
        )
        enqueued += job_id is not None
    if enqueued:
        logger.info("reconcile enqueued run checks", count=enqueued)
    return enqueued


def deploy_timeouts(db: Session, now: datetime, *, deploy_timeout: timedelta) -> int:
    """Fail Deploying deployments with no run result ``deploy_timeout`` after their dispatch,
    whatever GitHub says or can't say (a disconnected installation, a stuck run). Returns how
    many failed.
    """
    failed = 0
    for deployment in run_tracking.list_overdue_deploying(
        db, dispatched_before=now - deploy_timeout
    ):
        failed += deployment_service.fail_overdue(
            db, deployment.workspace_id, deployment.id, now=now, deploy_timeout=deploy_timeout
        )
    return failed


def expire_approvals(db: Session, now: datetime) -> int:
    """Expire each Awaiting approval deployment past its ``approval_expires_at``, in every
    workspace. Returns how many expired.
    """
    expired = 0
    for deployment in run_tracking.list_expired_approvals(db, now=now):
        expired += deployment_service.expire_approval(
            db, deployment.workspace_id, deployment.id, now=now
        )
    return expired


def refresh_setup_prs(db: Session, now: datetime, *, interval: timedelta) -> int:
    """Enqueue a ``github.refresh_setup_pr`` job for each setup pull request last seen open (it
    may have been merged or closed since; no webhook tells us). One slot per ``interval``
    window in the dedupe key, so a pull request is checked at most once per window. Returns how
    many were enqueued.
    """
    window = int(now.timestamp() // interval.total_seconds())
    enqueued = 0
    for row in run_tracking.list_open_setup_pull_requests(db):
        if row.pr_number is None:  # impossible for an opened row; nothing to ask about
            continue
        job_id = enqueue(
            db,
            row.workspace_id,
            JobKind.REFRESH_SETUP_PR,
            RefreshSetupPullRequestPayload(setup_pull_request_id=row.id, pr_number=row.pr_number),
            dedupe_key=f"{JobKind.REFRESH_SETUP_PR}:{row.id}:{row.pr_number}:{window}",
            max_attempts=3,
        )
        enqueued += job_id is not None
    if enqueued:
        logger.info("setup pull request refresh enqueued", count=enqueued)
    return enqueued


def default_sweeps(settings: Settings) -> list[Sweep]:
    quiet_after = timedelta(seconds=settings.reconcile_after_seconds)
    deploy_timeout = timedelta(seconds=settings.deploy_timeout_seconds)
    return [
        Sweep("retention", timedelta(days=1), retention),
        Sweep("expire_approvals", timedelta(seconds=60), expire_approvals),
        Sweep(
            "deploy_timeouts",
            RECONCILE_INTERVAL,
            partial(deploy_timeouts, deploy_timeout=deploy_timeout),
        ),
        Sweep(
            "reconcile_runs",
            RECONCILE_INTERVAL,
            partial(reconcile_runs, quiet_after=quiet_after),
        ),
        Sweep(
            "health_checks_due",
            HEALTH_CHECKS_DUE_INTERVAL,
            health_check_service.schedule_due_checks,
        ),
        Sweep(
            "refresh_setup_prs",
            SETUP_PR_REFRESH_INTERVAL,
            partial(refresh_setup_prs, interval=SETUP_PR_REFRESH_INTERVAL),
        ),
    ]
