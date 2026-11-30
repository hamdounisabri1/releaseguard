"""Periodic sweeps run by the worker loop (ADR-0004). Each one is idempotent.

Sprint 2 ships ``retention``, ``reconcile_runs`` and ``deploy_timeouts``; ``expire_approvals`` and
``health_checks_due`` join as their Tasks land.
"""

from datetime import datetime, timedelta
from functools import partial

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.repositories import job_queue, run_tracking
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services import deployment_service
from app.services.jobs import enqueue
from app.worker.runner import Sweep

logger = get_logger(__name__)

DONE_JOB_RETENTION = timedelta(days=7)
RECONCILE_INTERVAL = timedelta(seconds=60)


def retention(db: Session, now: datetime) -> None:
    """Delete ``done`` jobs older than 7 days (dead jobs stay for inspection)."""
    purged = job_queue.purge_done(db, before=now - DONE_JOB_RETENTION)
    if purged:
        logger.info("retention purged done jobs", count=purged)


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


def default_sweeps(settings: Settings) -> list[Sweep]:
    quiet_after = timedelta(seconds=settings.reconcile_after_seconds)
    deploy_timeout = timedelta(seconds=settings.deploy_timeout_seconds)
    return [
        Sweep("retention", timedelta(days=1), retention),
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
    ]
