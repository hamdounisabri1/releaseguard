"""The installation's repository list (SCRUM-114): enqueued when an installation turns active,
synced by the worker with no transaction open during the GitHub call, cleared on disconnect.
"""

import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.permissions import Role
from app.models import AuditLog, InstallationRepository, Integration, Job, Workspace
from app.models.enums import IntegrationStatus, JobStatus
from app.repositories import installation_repositories as store
from app.repositories import integrations as integration_repository
from app.repositories.installation_repositories import RepositoryRecord
from app.schemas.jobs import JobKind, SyncRepositoriesPayload
from app.services import integration_service
from app.services.github_client import (
    GitHubPermanentError,
    GitHubTransientError,
    InstallationRepositoryInfo,
)
from app.services.integration_service import InstallationInfo, VerificationRefused
from app.services.jobs import enqueue
from app.worker.handlers.github_repositories import sync_repositories_spec
from app.worker.runner import Worker, WorkerConfig
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_integration, make_workspace, make_workspace_user
from tests.github_fakes import make_client, repo_json, token_route

KIND = JobKind.SYNC_GITHUB_REPOSITORIES
INFO = InstallationInfo(account_login="octo", permissions={"actions": "write"})


def info(number: int, **overrides: object) -> InstallationRepositoryInfo:
    fields: dict[str, object] = {
        "github_repository_id": number,
        "owner": "octo",
        "name": f"repo-{number}",
        "default_branch": "main",
        "private": False,
        "archived": False,
    } | overrides
    return InstallationRepositoryInfo(**fields)  # type: ignore[arg-type]


class FakeLister:
    """``RepositoryLister``: a set of repositories, or an error GitHub answers with."""

    def __init__(
        self,
        repositories: Sequence[InstallationRepositoryInfo] = (),
        *,
        error: Exception | None = None,
        before_answer: object = None,
    ) -> None:
        self.repositories = list(repositories)
        self.error = error
        self.before_answer = before_answer
        self.calls: list[int] = []

    async def list_installation_repositories(
        self, installation_id: int
    ) -> list[InstallationRepositoryInfo]:
        self.calls.append(installation_id)
        if callable(self.before_answer):
            self.before_answer()
        if self.error is not None:
            raise self.error
        return list(self.repositories)


def _worker(db: Session, lister: FakeLister) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={KIND.value: sync_repositories_spec(lister)},
        config=WorkerConfig(backoff_base_seconds=1),
        clock=lambda: datetime.now(UTC) + timedelta(hours=1),
    )


def _sync_job(db: Session, workspace: Workspace, integration: Integration) -> uuid.UUID:
    job_id = enqueue(
        db,
        workspace.id,
        KIND,
        SyncRepositoriesPayload(integration_id=integration.id),
        dedupe_key=f"{KIND}:{integration.id}:{uuid.uuid4()}",
    )
    assert job_id is not None
    return job_id


def _stored(
    db: Session, workspace: Workspace, integration: Integration
) -> dict[int, tuple[str, ...]]:
    return {
        row.github_repository_id: (row.owner, row.name, row.default_branch)
        for row in store.list_for_integration(db, workspace.id, integration.id)
    }


def _actions(db: Session, integration: Integration) -> list[str]:
    return list(
        db.scalars(
            select(AuditLog.action).where(
                AuditLog.target_id == integration.id,
                AuditLog.action == "integration.repositories_synced",
            )
        ).all()
    )


def _sync_jobs(db: Session, workspace: Workspace) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(Job.workspace_id == workspace.id, Job.kind == KIND.value)
        ).all()
    )


# --- Enqueue on activation ------------------------------------------------------------------


def test_activation_enqueues_one_sync_job_in_the_same_transaction(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace, status=IntegrationStatus.PENDING)

    integration_service.complete_verification(db, workspace.id, integration.id, INFO)
    integration_service.complete_verification(db, workspace.id, integration.id, INFO)  # replay

    (job,) = _sync_jobs(db, workspace)
    assert job.payload == {"integration_id": str(integration.id)}
    assert job.dedupe_key == f"github.sync_repositories:{integration.id}:activated"
    assert job.status == JobStatus.PENDING.value


def test_a_refused_verification_enqueues_no_sync(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace, status=IntegrationStatus.PENDING)

    integration_service.complete_verification(
        db, workspace.id, integration.id, VerificationRefused.NOT_IN_USER_INSTALLATIONS
    )

    assert _sync_jobs(db, workspace) == []


# --- The sync -------------------------------------------------------------------------------


async def test_the_sync_stores_what_github_lists_and_audits_it(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    lister = FakeLister([info(1), info(2, private=True, archived=True)])
    _sync_job(db, workspace, integration)

    assert await _worker(db, lister).run_once() == 1

    assert lister.calls == [integration.installation_id]
    assert _stored(db, workspace, integration) == {
        1: ("octo", "repo-1", "main"),
        2: ("octo", "repo-2", "main"),
    }
    second = db.scalars(
        select(InstallationRepository).where(InstallationRepository.github_repository_id == 2)
    ).one()
    assert (second.private, second.archived) == (True, True)
    assert second.synced_at is not None
    audit = db.scalars(
        select(AuditLog).where(
            AuditLog.target_id == integration.id,
            AuditLog.action == "integration.repositories_synced",
        )
    ).one()
    assert audit.details_json == {"added": 2, "updated": 0, "removed": 0}


async def test_the_next_sync_adds_removes_and_updates(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    _sync_job(db, workspace, integration)
    await _worker(db, FakeLister([info(1), info(2), info(3)])).run_once()

    _sync_job(db, workspace, integration)
    lister = FakeLister([info(1), info(3, name="renamed", default_branch="trunk"), info(4)])
    await _worker(db, lister).run_once()

    assert _stored(db, workspace, integration) == {
        1: ("octo", "repo-1", "main"),
        3: ("octo", "renamed", "trunk"),
        4: ("octo", "repo-4", "main"),
    }
    audits = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.target_id == integration.id,
            AuditLog.action == "integration.repositories_synced",
        )
        .order_by(AuditLog.created_at, AuditLog.id)
    ).all()
    assert sorted(a.details_json["added"] for a in audits) == [1, 3]
    assert {"added": 1, "updated": 1, "removed": 1} in [a.details_json for a in audits]


async def test_a_sync_that_changes_nothing_writes_no_audit_entry(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    for _ in range(2):
        _sync_job(db, workspace, integration)
        await _worker(db, FakeLister([info(1)])).run_once()

    assert len(_actions(db, integration)) == 1


@pytest.mark.parametrize(
    "error",
    [GitHubPermanentError(403), GitHubTransientError(), TimeoutError()],
    ids=["refused", "unreachable", "timeout"],
)
async def test_a_github_failure_leaves_the_list_as_it_was_then_ends_dead(
    db: Session, error: Exception
) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    _sync_job(db, workspace, integration)
    await _worker(db, FakeLister([info(1), info(2)])).run_once()
    before = _stored(db, workspace, integration)
    job = db.get(Job, _sync_job(db, workspace, integration))
    assert job is not None
    job.max_attempts = 2
    db.commit()
    clock = [datetime.now(UTC) + timedelta(hours=1)]
    worker = _worker(db, FakeLister([info(9)], error=error))
    worker.clock = lambda: clock[0]

    await worker.run_once()  # attempt 1: retried
    db.refresh(job)
    assert job.status == JobStatus.PENDING.value
    assert _stored(db, workspace, integration) == before
    clock[0] += timedelta(minutes=5)
    await worker.run_once()  # attempt 2: dead

    db.refresh(job)
    assert job.status == JobStatus.DEAD.value
    assert job.last_error == type(error).__name__  # the class only
    assert _stored(db, workspace, integration) == before
    assert db.get(Integration, integration.id).status == IntegrationStatus.ACTIVE.value  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "status",
    [IntegrationStatus.PENDING, IntegrationStatus.INVALID, IntegrationStatus.DISCONNECTED],
)
async def test_only_an_active_integration_is_synced(db: Session, status: IntegrationStatus) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace, status=status)
    lister = FakeLister([info(1)])
    job_id = _sync_job(db, workspace, integration)

    await _worker(db, lister).run_once()

    assert lister.calls == []  # GitHub is never asked
    assert _stored(db, workspace, integration) == {}
    assert db.get(Job, job_id).status == JobStatus.DONE.value  # type: ignore[union-attr]


async def test_a_disconnect_during_the_github_call_wins(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)

    def disconnect() -> None:
        integration.status = IntegrationStatus.DISCONNECTED.value
        db.flush()

    lister = FakeLister([info(1)], before_answer=disconnect)
    _sync_job(db, workspace, integration)

    await _worker(db, lister).run_once()

    assert lister.calls == [integration.installation_id]
    assert _stored(db, workspace, integration) == {}
    assert _actions(db, integration) == []


# --- Disconnect, scoping, cascade -----------------------------------------------------------


async def test_disconnect_empties_the_list(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    sign_in(db_client, db, make_workspace_user(db, workspace, Role.ADMIN).id, workspace.id)
    integration = make_integration(db, workspace)
    _sync_job(db, workspace, integration)
    await _worker(db, FakeLister([info(1), info(2)])).run_once()
    assert len(_stored(db, workspace, integration)) == 2

    response = await db_client.delete(
        f"/api/v1/integrations/{integration.id}", headers={"Origin": SITE_ORIGIN}
    )

    assert response.status_code == 204
    assert _stored(db, workspace, integration) == {}
    assert db.scalar(select(func.count()).select_from(InstallationRepository)) == 0


async def test_another_workspace_never_sees_or_changes_the_list(db: Session) -> None:
    workspace = make_workspace(db)
    other = make_workspace(db)
    integration = make_integration(db, workspace)
    _sync_job(db, workspace, integration)
    await _worker(db, FakeLister([info(1)])).run_once()

    assert store.list_for_integration(db, other.id, integration.id) == []
    # The worker's write for another workspace's integration id finds nothing and stores nothing.
    assert (
        integration_service.store_repositories(
            db,
            other.id,
            integration.id,
            [RepositoryRecord(7, "evil", "repo", "main", False, False)],
        )
        is None
    )
    assert store.delete_for_integration(db, other.id, integration.id) == 0
    assert set(_stored(db, workspace, integration)) == {1}


def test_deleting_the_integration_row_cascades(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    store.replace(
        db,
        workspace.id,
        integration.id,
        [RepositoryRecord(1, "octo", "repo-1", "main", False, False)],
        datetime.now(UTC),
    )
    db.flush()

    db.execute(delete(Integration).where(Integration.id == integration.id))
    db.expire_all()

    assert db.scalar(select(func.count()).select_from(InstallationRepository)) == 0


# --- Review fixes ----------------------------------------------------------------------------


def test_synced_at_moves_on_every_row_a_sync_keeps(db: Session) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    first = datetime(2026, 12, 1, tzinfo=UTC)
    second = first + timedelta(hours=1)
    records = [
        RepositoryRecord(1, "octo", "repo-1", "main", False, False),
        RepositoryRecord(2, "octo", "repo-2", "main", False, False),
    ]
    store.replace(db, workspace.id, integration.id, records, first)

    counts = store.replace(db, workspace.id, integration.id, records, second)

    assert not counts.changed  # nothing to audit...
    stamps = {r.synced_at for r in store.list_for_integration(db, workspace.id, integration.id)}
    assert stamps == {second}  # ...but the last successful sync is recorded


async def test_a_listing_that_shifts_while_paging_leaves_the_stored_list_alone(
    db: Session, gh: respx.MockRouter
) -> None:
    workspace = make_workspace(db)
    integration = make_integration(db, workspace)
    _sync_job(db, workspace, integration)
    await _worker(db, FakeLister([info(1), info(2)])).run_once()
    before = _stored(db, workspace, integration)
    token_route(gh, integration.installation_id)

    def answer(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        items = {1: range(1, 101), 2: range(101, 201), 3: range(201, 250)}[page]
        return httpx.Response(
            200, json={"total_count": 250, "repositories": [repo_json(n) for n in items]}
        )

    gh.get("/installation/repositories").mock(side_effect=answer)
    job_id = _sync_job(db, workspace, integration)
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={KIND.value: sync_repositories_spec(make_client())},
        config=WorkerConfig(backoff_base_seconds=1),
        clock=lambda: datetime.now(UTC) + timedelta(hours=1),
    )

    await worker.run_once()

    job = db.get(Job, job_id)
    assert job is not None and job.status == JobStatus.PENDING.value  # retried later
    assert _stored(db, workspace, integration) == before  # nothing deleted


@pytest.fixture
def committed_integration(
    engine: Engine,
) -> Iterator[tuple[sessionmaker[Session], uuid.UUID, uuid.UUID]]:
    """A really committed workspace and active integration (two connections must see it), and
    its cleanup: the data of other tests is never touched.
    """
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as db:
        workspace = make_workspace(db)
        integration = make_integration(db, workspace)
        workspace_id, integration_id = workspace.id, integration.id
        db.commit()
    try:
        yield factory, workspace_id, integration_id
    finally:
        with factory() as db:
            db.execute(delete(Job).where(Job.workspace_id == workspace_id))
            db.execute(delete(Integration).where(Integration.id == integration_id))
            db.execute(delete(Workspace).where(Workspace.id == workspace_id))
            db.commit()


@pytest.mark.parametrize("lock_first", [False, True], ids=["committed-before", "holds-the-lock"])
async def test_a_disconnect_that_gets_in_before_the_write_stores_nothing(
    committed_integration: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID],
    lock_first: bool,
) -> None:
    factory, workspace_id, integration_id = committed_integration
    timers: list[threading.Timer] = []

    def disconnect() -> None:
        other = factory()
        row = integration_repository.get_for_update(other, workspace_id, integration_id)
        assert row is not None
        row.status = IntegrationStatus.DISCONNECTED.value
        other.flush()

        def finish() -> None:
            other.commit()
            other.close()

        if lock_first:
            # The disconnect still holds the row lock when the write starts: the write waits.
            timer = threading.Timer(0.3, finish)
            timers.append(timer)
            timer.start()
        else:
            finish()

    lister = FakeLister([info(1)], before_answer=disconnect)
    with factory() as db:
        enqueue(
            db,
            workspace_id,
            KIND,
            SyncRepositoriesPayload(integration_id=integration_id),
            dedupe_key=f"{KIND}:{integration_id}:{uuid.uuid4()}",
        )
        db.commit()
    worker = Worker(
        session=factory,
        jobs={KIND.value: sync_repositories_spec(lister)},
        config=WorkerConfig(backoff_base_seconds=1),
        clock=lambda: datetime.now(UTC) + timedelta(hours=1),
    )

    await worker.run_once()
    for timer in timers:
        timer.join()

    with factory() as db:
        assert store.list_for_integration(db, workspace_id, integration_id) == []
        status = db.scalar(select(Integration.status).where(Integration.id == integration_id))
        assert status == IntegrationStatus.DISCONNECTED.value
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.target_id == integration_id)
            )
            == 0
        )
