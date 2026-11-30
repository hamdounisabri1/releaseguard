"""The dispatch job (SCRUM-44): Queued → Deploying with the run's id and URL, retries,
exhausted retries → Failed (``dispatch_failed``), refusals, and no double dispatch.
"""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deployment, DeploymentEvent, Job
from app.models.enums import DeploymentStatus, EventSource, IntegrationStatus, JobStatus
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
from app.worker.handlers.deployments import dispatch_spec
from app.worker.runner import Worker, WorkerConfig
from tests.factories import Pipeline, make_pipeline
from tests.github_fakes import API, INSTALLATION_TOKEN, make_client, run_json, token_route

CONFIG = WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600)


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now


def _queued(db: Session, pipeline: Pipeline) -> Deployment:
    deployment = deployment_service.create_deployment(
        db,
        release=pipeline.release,
        environment=pipeline.environment,
        status=DeploymentStatus.QUEUED,
        actor=Actor.system(pipeline.workspace.id),
        source=EventSource.POLICY,
    )
    db.commit()
    return deployment


def _worker(db: Session, clock: Clock) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.DISPATCH_DEPLOYMENT.value: dispatch_spec(make_client())},
        config=CONFIG,
        clock=clock,
    )


def _dispatch_route(gh: respx.MockRouter, pipeline: Pipeline) -> respx.Route:
    repo = pipeline.application.repository_name
    return gh.post(f"/repos/octo/{repo}/actions/workflows/deploy.yml/dispatches")


def _runs_route(gh: respx.MockRouter, pipeline: Pipeline) -> respx.Route:
    repo = pipeline.application.repository_name
    return gh.get(f"/repos/octo/{repo}/actions/workflows/deploy.yml/runs")


def _ok(run_id: int = 31) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "workflow_run_id": run_id,
            "run_url": f"{API}/repos/octo/repo/actions/runs/{run_id}",
            "html_url": f"https://github.com/octo/repo/actions/runs/{run_id}",
        },
    )


def _fresh(db: Session, deployment: Deployment) -> Deployment:
    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    return row


def _moves(db: Session, deployment: Deployment) -> list[tuple[str | None, str]]:
    """Every (from, to) recorded for ``deployment``, sorted (one test transaction shares now())."""
    events = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    )
    return sorted(((e.from_status, e.to_status) for e in events), key=lambda m: m[0] or "")


def _job(db: Session, deployment: Deployment) -> Job:
    return db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment.id}")
    ).one()


async def test_dispatch_moves_queued_to_deploying_with_the_run(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    route = _dispatch_route(gh, pipeline).mock(return_value=_ok(31))

    assert await _worker(db, Clock()).run_once() == 1

    row = _fresh(db, deployment)
    assert row.status == "deploying"
    assert row.workflow_run_id == 31
    assert row.workflow_url == "https://github.com/octo/repo/actions/runs/31"
    assert row.dispatched_at is not None
    request = route.calls[0].request
    assert request.headers["Authorization"] == f"Bearer {INSTALLATION_TOKEN}"
    # Exactly the four deploy.yml inputs, from stored rows, on the default branch.
    assert json.loads(request.content) == {
        "ref": "main",
        "inputs": {
            "release_id": str(pipeline.release.id),
            "image_digest": pipeline.release.image_digest,
            "environment": "development",
            "deployment_id": str(deployment.id),
        },
    }
    assert _job(db, deployment).status == JobStatus.DONE.value
    events = db.scalars(
        select(DeploymentEvent.to_status)
        .where(DeploymentEvent.deployment_id == deployment.id)
        .order_by(DeploymentEvent.created_at)
    ).all()
    assert list(events) == ["queued", "deploying"]


async def test_a_dispatch_that_keeps_failing_is_retried_then_fails_the_deployment(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    dispatch = _dispatch_route(gh, pipeline).mock(side_effect=httpx.ConnectTimeout("slow"))
    _runs_route(gh, pipeline).mock(return_value=httpx.Response(200, json={"workflow_runs": []}))
    clock = Clock()
    worker = _worker(db, clock)

    await worker.run_once()
    assert _fresh(db, deployment).status == "queued"  # retried, still consistent
    assert _job(db, deployment).status == JobStatus.PENDING.value

    for _ in range(4):
        clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)
        await worker.run_once()

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "dispatch_failed")
    assert row.workflow_run_id is None and row.dispatched_at is None
    assert _job(db, deployment).status == JobStatus.DEAD.value
    # Never Deploying, one Failed event, and no job beyond the dead dispatch.
    assert _moves(db, deployment) == [(None, "queued"), ("queued", "failed")]
    assert db.scalars(select(Job.kind).where(Job.workspace_id == row.workspace_id)).all() == [
        JobKind.DISPATCH_DEPLOYMENT.value
    ]
    # A connection that never opened is provably unsent: retried in place (3 tries per attempt).
    assert dispatch.call_count == 15


async def test_a_refused_dispatch_fails_at_once(db: Session, gh: respx.MockRouter) -> None:
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    _dispatch_route(gh, pipeline).mock(return_value=httpx.Response(422))

    await _worker(db, Clock()).run_once()

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "dispatch_failed")
    event = db.scalars(
        select(DeploymentEvent).where(
            DeploymentEvent.deployment_id == deployment.id, DeploymentEvent.to_status == "failed"
        )
    ).one()
    assert event.details["reason"] == "github_422"
    assert _job(db, deployment).status == JobStatus.DONE.value


@pytest.mark.parametrize(
    "status", [None, IntegrationStatus.PENDING, IntegrationStatus.DISCONNECTED]
)
async def test_without_an_active_installation_nothing_is_dispatched(
    db: Session, gh: respx.MockRouter, status: IntegrationStatus | None
) -> None:
    pipeline = make_pipeline(db, integration_status=status)
    deployment = _queued(db, pipeline)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=_ok())

    await _worker(db, Clock()).run_once()

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "dispatch_failed")
    assert dispatch.call_count == 0


async def test_a_deployment_no_longer_queued_is_not_dispatched(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline = make_pipeline(db)
    deployment = _queued(db, pipeline)
    deployment_service.transition(
        db,
        deployment,
        DeploymentStatus.CANCELLED,
        actor=Actor.system(pipeline.workspace.id),
        source=EventSource.USER,
    )
    db.commit()
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=_ok())

    await _worker(db, Clock()).run_once()

    assert _fresh(db, deployment).status == "cancelled"
    assert dispatch.call_count == 0
    assert _job(db, deployment).status == JobStatus.DONE.value


async def test_a_retry_finds_the_run_an_earlier_attempt_started(
    db: Session, gh: respx.MockRouter
) -> None:
    """The first dispatch answered 502 but started the run anyway: no second run."""
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=httpx.Response(502))
    title = deployment_service.run_name(deployment.id)
    _runs_route(gh, pipeline).mock(
        return_value=httpx.Response(
            200,
            json={"workflow_runs": [run_json(8, "deploy-someone-else"), run_json(9, title)]},
        )
    )
    clock = Clock()
    worker = _worker(db, clock)

    await worker.run_once()
    clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)
    await worker.run_once()

    row = _fresh(db, deployment)
    assert (row.status, row.workflow_run_id) == ("deploying", 9)
    assert dispatch.call_count == 1


async def test_a_repository_outside_the_installations_account_is_never_dispatched(
    db: Session, gh: respx.MockRouter
) -> None:
    """An installation linked to this workspace can't be pointed at another owner's repo."""
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    pipeline.integration.account_login = "someone-else"
    db.flush()
    deployment = _queued(db, pipeline)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=_ok())

    await _worker(db, Clock()).run_once()

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "dispatch_failed")
    assert dispatch.call_count == 0


async def test_the_owner_check_ignores_case(db: Session, gh: respx.MockRouter) -> None:
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    pipeline.integration.account_login = "OCTO"
    db.flush()
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    _dispatch_route(gh, pipeline).mock(return_value=_ok())

    await _worker(db, Clock()).run_once()

    assert _fresh(db, deployment).status == "deploying"


async def test_after_an_ambiguous_failure_the_job_never_dispatches_again(
    db: Session, gh: respx.MockRouter
) -> None:
    """A 502 may hide a started run: later attempts only look it up, even when the runs list
    never shows it, and the deployment ends Failed without a second run.
    """
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=httpx.Response(502))
    runs = _runs_route(gh, pipeline).mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    clock = Clock()
    worker = _worker(db, clock)

    for _ in range(5):
        await worker.run_once()
        clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", "dispatch_failed")
    assert dispatch.call_count == 1
    assert runs.call_count == 4


async def test_a_read_timeout_after_sending_is_ambiguous_too(
    db: Session, gh: respx.MockRouter
) -> None:
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    dispatch = _dispatch_route(gh, pipeline).mock(side_effect=httpx.ReadTimeout("slow"))
    title = deployment_service.run_name(deployment.id)
    _runs_route(gh, pipeline).mock(
        return_value=httpx.Response(200, json={"workflow_runs": [run_json(12, title)]})
    )
    clock = Clock()
    worker = _worker(db, clock)

    await worker.run_once()
    clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)
    await worker.run_once()

    assert (_fresh(db, deployment).status, _fresh(db, deployment).workflow_run_id) == (
        "deploying",
        12,
    )
    assert dispatch.call_count == 1


async def test_an_application_without_a_repository_id_is_never_dispatched(
    db: Session, gh: respx.MockRouter
) -> None:
    """Its run results could never be matched to it (webhooks bind by repository id)."""
    pipeline = make_pipeline(db)
    pipeline.application.repository_id = None
    db.flush()
    deployment = _queued(db, pipeline)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=_ok())

    await _worker(db, Clock()).run_once()

    assert _fresh(db, deployment).status == "failed"
    assert dispatch.call_count == 0


async def test_a_failed_lookup_after_an_ambiguous_attempt_never_re_enables_dispatch(
    db: Session, gh: respx.MockRouter
) -> None:
    """502 on the dispatch, then the runs lookup fails too: still no second POST."""
    pipeline = make_pipeline(db)
    assert pipeline.integration is not None
    deployment = _queued(db, pipeline)
    token_route(gh, pipeline.integration.installation_id)
    dispatch = _dispatch_route(gh, pipeline).mock(return_value=httpx.Response(502))
    _runs_route(gh, pipeline).mock(return_value=httpx.Response(503))
    clock = Clock()
    worker = _worker(db, clock)

    for _ in range(5):
        await worker.run_once()
        clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)

    assert _fresh(db, deployment).status == "failed"
    assert dispatch.call_count == 1
