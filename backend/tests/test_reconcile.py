"""The reconcile sweep and job (SCRUM-47): a Deploying deployment whose webhook went missing is
read from the API and applied; a run GitHub never heard of fails it with ``run_not_found``
after ``DISPATCH_TIMEOUT_SECONDS``.
"""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deployment, DeploymentEvent, Job
from app.models.enums import DeploymentStatus, EventSource
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
from app.worker.handlers.deployments import reconcile_spec
from app.worker.runner import Worker, WorkerConfig
from app.worker.sweeps import deploy_timeouts, reconcile_runs
from tests.factories import Pipeline, make_deployment, make_pipeline
from tests.github_fakes import make_client, run_json, token_route

QUIET = timedelta(minutes=5)
TIMEOUT = timedelta(minutes=10)
RUN_ID = 777
CONFIG = WorkerConfig(lease_seconds=60)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _deploying(db: Session, dispatched_ago: timedelta) -> tuple[Pipeline, Deployment]:
    pipeline = make_pipeline(db)
    deployment = make_deployment(
        db, pipeline.release, pipeline.environment, DeploymentStatus.DEPLOYING
    )
    deployment.workflow_run_id = RUN_ID
    deployment.dispatched_at = datetime.now(UTC) - dispatched_ago
    db.commit()
    return pipeline, deployment


def _reconcile_jobs(db: Session, deployment: Deployment) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == JobKind.RECONCILE_RUN.value,
                Job.payload["deployment_id"].astext == str(deployment.id),
            )
        )
    )


def _fresh(db: Session, deployment: Deployment) -> Deployment:
    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    return row


def _run_route(gh: respx.MockRouter, pipeline: Pipeline) -> respx.Route:
    assert pipeline.integration is not None
    token_route(gh, pipeline.integration.installation_id)
    return gh.get(f"/repos/octo/{pipeline.application.repository_name}/actions/runs/{RUN_ID}")


async def _reconcile(db: Session, deployment: Deployment, now: datetime) -> None:
    """One sweep, then one worker iteration over the job it enqueued."""
    assert reconcile_runs(db, now, quiet_after=QUIET) >= 1
    assert _reconcile_jobs(db, deployment)
    db.commit()
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.RECONCILE_RUN.value: reconcile_spec(make_client(), dispatch_timeout=TIMEOUT)},
        config=CONFIG,
        clock=Clock(now),
    )
    assert await worker.run_once() == 1


# --- The sweep ------------------------------------------------------------------------------


def test_a_quiet_deploying_deployment_gets_one_check_per_window(db: Session) -> None:
    _, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    now = datetime.now(UTC)

    reconcile_runs(db, now, quiet_after=QUIET)
    reconcile_runs(db, now + timedelta(seconds=1), quiet_after=QUIET)

    [job] = _reconcile_jobs(db, deployment)
    assert job.workspace_id == deployment.workspace_id
    # The next window gets its own check.
    reconcile_runs(db, now + QUIET, quiet_after=QUIET)
    assert len(_reconcile_jobs(db, deployment)) == 2


def test_recent_activity_and_other_states_are_left_alone(db: Session) -> None:
    _, fresh = _deploying(db, dispatched_ago=timedelta(minutes=1))
    pipeline = make_pipeline(db)
    queued = make_deployment(db, pipeline.release, pipeline.environment, DeploymentStatus.QUEUED)
    db.flush()

    reconcile_runs(db, datetime.now(UTC), quiet_after=QUIET)

    assert _reconcile_jobs(db, fresh) == []
    assert _reconcile_jobs(db, queued) == []


def test_a_recent_event_counts_as_activity(db: Session) -> None:
    pipeline = make_pipeline(db)
    deployment = deployment_service.create_deployment(
        db,
        release=pipeline.release,
        environment=pipeline.environment,
        status=DeploymentStatus.QUEUED,
        actor=Actor.system(pipeline.workspace.id),
        source=EventSource.POLICY,
    )
    deployment_service.record_dispatch(
        db,
        pipeline.workspace.id,
        deployment.id,
        workflow_run_id=RUN_ID,
        workflow_url="https://github.com/x",
        now=datetime.now(UTC) - timedelta(hours=1),  # an old dispatch time, but a new event
    )
    reconcile_runs(db, datetime.now(UTC) + timedelta(minutes=1), quiet_after=QUIET)
    assert _reconcile_jobs(db, deployment) == []


# --- The job --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("conclusion", "status", "error_code"),
    [("success", "verifying", None), ("failure", "failed", "run_failed")],
)
async def test_a_lost_webhook_is_recovered_from_the_api(
    db: Session, gh: respx.MockRouter, conclusion: str, status: str, error_code: str | None
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    _run_route(gh, pipeline).mock(
        return_value=httpx.Response(200, json=run_json(RUN_ID, "x", conclusion=conclusion))
    )

    await _reconcile(db, deployment, datetime.now(UTC))

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == (status, error_code)


async def test_a_run_still_in_progress_is_left_running(db: Session, gh: respx.MockRouter) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=30))
    _run_route(gh, pipeline).mock(
        return_value=httpx.Response(
            200, json=run_json(RUN_ID, "x", status="in_progress", conclusion=None)
        )
    )

    await _reconcile(db, deployment, datetime.now(UTC))

    assert _fresh(db, deployment).status == "deploying"


async def test_a_missing_run_waits_until_the_dispatch_timeout(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    _run_route(gh, pipeline).mock(return_value=httpx.Response(404))

    await _reconcile(db, deployment, datetime.now(UTC))

    assert _fresh(db, deployment).status == "deploying"


async def test_a_run_that_never_appears_fails_with_run_not_found(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=TIMEOUT + timedelta(minutes=1))
    route = _run_route(gh, pipeline).mock(return_value=httpx.Response(404))

    await _reconcile(db, deployment, datetime.now(UTC))

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "run_not_found")
    assert route.call_count == 1
    [failed] = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    ).all()
    assert (failed.from_status, failed.to_status) == ("deploying", "failed")


async def test_a_deployment_the_webhook_already_moved_is_not_read_again(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    route = _run_route(gh, pipeline).mock(return_value=httpx.Response(404))
    assert reconcile_runs(db, datetime.now(UTC), quiet_after=QUIET) == 1
    # The webhook arrives between the sweep and the job.
    deployment_service.apply_run_result(db, deployment, "success", source=EventSource.WEBHOOK)
    db.commit()
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.RECONCILE_RUN.value: reconcile_spec(make_client(), dispatch_timeout=TIMEOUT)},
        config=CONFIG,
        clock=Clock(datetime.now(UTC)),
    )

    await worker.run_once()

    assert _fresh(db, deployment).status == "verifying"
    assert route.call_count == 0


# --- Deploy timeout (no GitHub access needed) -----------------------------------------------

DEPLOY_TIMEOUT = timedelta(hours=1)


def test_a_deployment_stuck_in_deploying_fails_after_the_deploy_timeout(db: Session) -> None:
    """Even with the installation disconnected, so neither webhooks nor reconcile can help."""
    pipeline, overdue = _deploying(db, dispatched_ago=DEPLOY_TIMEOUT + timedelta(minutes=1))
    assert pipeline.integration is not None
    pipeline.integration.status = "disconnected"
    _, recent = _deploying(db, dispatched_ago=timedelta(minutes=30))
    db.flush()

    assert deploy_timeouts(db, datetime.now(UTC), deploy_timeout=DEPLOY_TIMEOUT) == 1

    row = _fresh(db, overdue)
    assert (row.status, row.error_code) == ("failed", "run_failed")
    event = db.scalars(
        select(DeploymentEvent).where(
            DeploymentEvent.deployment_id == overdue.id, DeploymentEvent.to_status == "failed"
        )
    ).one()
    assert event.details["reason"] == "deploy_timeout"
    assert _fresh(db, recent).status == "deploying"


async def test_a_refused_reconcile_leaves_the_deployment_to_the_timeout(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    assert pipeline.integration is not None
    gh.post(f"/app/installations/{pipeline.integration.installation_id}/access_tokens").mock(
        return_value=httpx.Response(403)
    )

    await _reconcile(db, deployment, datetime.now(UTC))

    assert _fresh(db, deployment).status == "deploying"
    [job] = _reconcile_jobs(db, deployment)
    assert job.status == "done"  # no retry storm; the deploy timeout ends it


async def test_reconcile_skips_a_repository_outside_the_installations_account(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, dispatched_ago=timedelta(minutes=6))
    assert pipeline.integration is not None
    pipeline.integration.account_login = "someone-else"
    db.commit()
    route = _run_route(gh, pipeline).mock(return_value=httpx.Response(404))

    await _reconcile(db, deployment, datetime.now(UTC))

    assert route.call_count == 0
    assert _fresh(db, deployment).status == "deploying"
