"""Cancel after dispatch and idempotency replays (SCRUM-66): a refused cancel leaves every row
as it was, and a replayed ``Idempotency-Key`` never makes a second deployment.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.permissions import Role
from app.models import (
    Application,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Environment,
    Job,
    Release,
    Workspace,
)
from app.models.enums import DeploymentStatus, EnvironmentType, JobStatus
from app.repositories import jobs as job_repository
from app.services import deployment_service
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts

URL = "/api/v1/deployments"
ORIGIN = {"Origin": SITE_ORIGIN}
E = EnvironmentType
S = DeploymentStatus


def _setup(db: Session) -> tuple[Workspace, dict[EnvironmentType, Environment], Release]:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    return workspace, make_standard_environments(db, application), make_release(db, application)


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> None:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)


def _body(release: Release, environment: Environment, **extra: Any) -> dict[str, Any]:
    return {"release_id": str(release.id), "environment_id": str(environment.id), **extra}


def _key(key: str) -> dict[str, str]:
    return {**ORIGIN, "Idempotency-Key": key}


def _jobs(db: Session, deployment_id: uuid.UUID | str) -> list[Job]:
    return list(
        db.scalars(select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment_id}"))
    )


def _facts(db: Session, deployment: Deployment) -> tuple[Any, ...]:
    db.refresh(deployment)
    events = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    ).all()
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment.id)).all()
    return (deployment.status, deployment.finished_at, len(events), len(audit), table_counts(db))


@pytest.mark.parametrize(
    "status",
    [S.DEPLOYING, S.VERIFYING, S.SUCCEEDED, S.FAILED, S.REJECTED, S.EXPIRED, S.CANCELLED],
)
async def test_cancel_after_dispatch_is_409_and_changes_nothing(
    db_client: AsyncClient, db: Session, status: DeploymentStatus
) -> None:
    workspace, environments, release = _setup(db)
    deployment = make_deployment(db, release, environments[E.DEVELOPMENT], status)
    _as(db_client, db, workspace, Role.ADMIN)
    before = _facts(db, deployment)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_cancellable"
    assert _facts(db, deployment) == before
    assert deployment.status == status.value


@pytest.mark.parametrize("started", ["running", "retried"])
async def test_cancel_once_the_dispatch_job_started_is_409(
    db_client: AsyncClient, db: Session, started: str
) -> None:
    workspace, environments, release = _setup(db)
    _as(db_client, db, workspace, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    deployment = db.get(Deployment, uuid.UUID(created.json()["id"]))
    assert deployment is not None and deployment.status == "queued"
    (job,) = _jobs(db, deployment.id)
    if started == "running":
        job.status = JobStatus.RUNNING.value
    job.attempts = 1
    db.flush()
    before = _facts(db, deployment)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]["status"]) == ("not_cancellable", "dispatch_started")
    assert _facts(db, deployment) == before
    assert deployment.status == "queued"


async def test_cancel_while_a_worker_holds_the_dispatch_job_is_409(
    db_client: AsyncClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker holding the job's row lock (claiming it, or burying it and about to fail the
    deployment) means the dispatch may have started: 409, never a wait that could deadlock."""
    workspace, environments, release = _setup(db)
    _as(db_client, db, workspace, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    deployment = db.get(Deployment, uuid.UUID(created.json()["id"]))
    assert deployment is not None and deployment.status == "queued"

    def locked(*args: Any, **kwargs: Any) -> Job | None:
        raise job_repository.JobLockedError()

    monkeypatch.setattr(job_repository, "lock_dispatch_job", locked)
    before = _facts(db, deployment)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]["status"]) == ("not_cancellable", "dispatch_started")
    assert _facts(db, deployment) == before


@pytest.fixture
def committed_job(engine: Engine) -> Iterator[tuple[sessionmaker[Session], uuid.UUID]]:
    """A real, committed dispatch job (no workspace) for a made-up deployment id; deleted after.
    Row locks only conflict across transactions, so this can't use the rolled-back session."""
    factory = sessionmaker(engine, expire_on_commit=False)
    deployment_id = uuid.uuid4()
    with factory() as setup:
        setup.add(Job(kind="test.lock", dedupe_key=f"deployment.dispatch:{deployment_id}"))
        setup.commit()
    try:
        yield factory, deployment_id
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Job).where(Job.kind == "test.lock"))
            cleanup.commit()


def _held_lock_query(deployment_id: uuid.UUID) -> Any:
    return (
        select(Job)
        .where(Job.dedupe_key == f"deployment.dispatch:{deployment_id}")
        .with_for_update()
    )


def test_locking_a_job_another_transaction_holds_refuses_at_once(
    committed_job: tuple[sessionmaker[Session], uuid.UUID],
) -> None:
    factory, deployment_id = committed_job
    with factory() as worker, factory() as api:
        assert worker.scalar(_held_lock_query(deployment_id)) is not None  # the worker's lock

        with pytest.raises(job_repository.JobLockedError):
            job_repository.lock_dispatch_job(api, None, deployment_id)  # type: ignore[arg-type]
        assert api.scalar(select(Job.id).limit(1)) is not None  # the transaction still works

        worker.rollback()
        job = job_repository.lock_dispatch_job(api, None, deployment_id)  # type: ignore[arg-type]
        assert job is not None and job.dedupe_key == f"deployment.dispatch:{deployment_id}"
        api.rollback()


async def test_a_fresh_key_for_a_busy_environment_is_still_409(
    db_client: AsyncClient, db: Session
) -> None:
    """The index-race branch re-reads by key; a key nobody used must not hide the busy 409."""
    workspace, environments, release = _setup(db)
    other = make_release(db, db.get(Application, release.application_id))  # type: ignore[arg-type]
    make_deployment(db, other, environments[E.DEVELOPMENT], S.QUEUED)
    _as(db_client, db, workspace, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=_key("k-busy")
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before


async def test_a_cancelled_queued_deployment_is_not_dispatched(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, environments, release = _setup(db)
    _as(db_client, db, workspace, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    deployment_id = uuid.UUID(created.json()["id"])

    cancelled = await db_client.post(f"{URL}/{deployment_id}/cancel", headers=ORIGIN)

    assert cancelled.status_code == 200
    assert deployment_service.prepare_dispatch(db, workspace.id, deployment_id) is None


async def test_a_replay_after_cancel_returns_the_cancelled_deployment(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, environments, release = _setup(db)
    _as(db_client, db, workspace, Role.DEVELOPER)
    body = _body(release, environments[E.DEVELOPMENT])
    first = await db_client.post(URL, json=body, headers=_key("k-cancel"))
    deployment_id = first.json()["id"]
    await db_client.post(f"{URL}/{deployment_id}/cancel", headers=ORIGIN)
    before = table_counts(db)

    replay = await db_client.post(URL, json=body, headers=_key("k-cancel"))

    assert replay.status_code == 202
    assert replay.json()["id"] == deployment_id
    assert replay.json()["status"] == "cancelled"
    assert table_counts(db) == before
    assert len(_jobs(db, deployment_id)) == 1


async def test_the_same_key_gives_the_same_deployment_and_one_job(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, environments, release = _setup(db)
    _as(db_client, db, workspace, Role.DEVELOPER)
    body = _body(release, environments[E.DEVELOPMENT])

    first = await db_client.post(URL, json=body, headers=_key("k-same"))
    second = await db_client.post(URL, json=body, headers=_key("k-same"))

    assert first.json()["id"] == second.json()["id"]
    assert first.json()["status"] == second.json()["status"]
    assert len(_jobs(db, first.json()["id"])) == 1


async def test_a_key_reused_with_another_release_is_422_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, environments, release = _setup(db)
    other_release = make_release(db, db.get(Application, release.application_id))  # type: ignore[arg-type]
    _as(db_client, db, workspace, Role.DEVELOPER)
    first = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=_key("k-rel")
    )
    assert first.status_code == 202
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(other_release, environments[E.DEVELOPMENT]), headers=_key("k-rel")
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert table_counts(db) == before
