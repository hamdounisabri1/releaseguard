"""`GET`/`POST /releases/{id}/release-notes` (SCRUM-142): who may ask, what a request writes."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, Job, Workspace
from app.models.ai import AIReleaseNotes
from app.models.enums import AIReportStatus
from app.repositories import ai_release_notes
from app.schemas.ai import ReleaseNotes
from app.schemas.jobs import JobKind
from app.services import release_notes_service
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import Pipeline, make_pipeline, make_workspace, make_workspace_user
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
ACTION = "release.ai_notes_requested"


def _url(release_id: uuid.UUID) -> str:
    return f"/api/v1/releases/{release_id}/release-notes"


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)
    return user.id


def _pipeline(db: Session) -> tuple[Pipeline, uuid.UUID]:
    pipeline = make_pipeline(db)
    return pipeline, pipeline.release.id


def _jobs(db: Session, release_id: uuid.UUID) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == JobKind.AI_RELEASE_NOTES.value,
                Job.dedupe_key.like(f"ai_release_notes:{release_id}:%"),
            )
        )
    )


def _audits(db: Session, release_id: uuid.UUID) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == ACTION, AuditLog.target_id == release_id)
        )
    )


@pytest.fixture
def ai_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release_notes_service, "_ai_enabled", lambda: True)


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_a_role_that_may_ask_enqueues_one_job_and_audits_it(
    db_client: AsyncClient, db: Session, ai_on: None, role: Role
) -> None:
    pipeline, release_id = _pipeline(db)
    user_id = _as(db_client, db, pipeline.workspace.id, role)

    response = await db_client.post(_url(release_id), headers=ORIGIN)

    assert response.status_code == 202, response.text
    assert response.json() == {"enabled": True, "in_progress": True, "notes": None}
    assert len(_jobs(db, release_id)) == 1
    assert [a.actor_id for a in _audits(db, release_id)] == [user_id]


@pytest.mark.parametrize("running", [False, True])
async def test_a_request_while_a_job_is_open_adds_nothing(
    db_client: AsyncClient, db: Session, ai_on: None, running: bool
) -> None:
    pipeline, release_id = _pipeline(db)
    _as(db_client, db, pipeline.workspace.id, Role.DEVELOPER)
    await db_client.post(_url(release_id), headers=ORIGIN)
    if running:
        for job in _jobs(db, release_id):
            job.status = "running"
        db.flush()
    before = table_counts(db)

    response = await db_client.post(_url(release_id), headers=ORIGIN)

    assert response.status_code == 202
    assert response.json()["in_progress"] is True
    assert table_counts(db) == before
    assert len(_jobs(db, release_id)) == 1


async def test_a_request_after_the_job_finished_enqueues_a_new_one(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, release_id = _pipeline(db)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)
    await db_client.post(_url(release_id), headers=ORIGIN)
    for job in _jobs(db, release_id):
        job.status = "done"
    db.flush()

    response = await db_client.post(_url(release_id), headers=ORIGIN)

    assert response.status_code == 202
    assert response.json()["in_progress"] is True
    assert len(_jobs(db, release_id)) == 2
    assert len(_audits(db, release_id)) == 2


@pytest.mark.parametrize("role", [Role.VIEWER, Role.REVIEWER])
async def test_viewer_and_reviewer_cannot_request(
    db_client: AsyncClient, db: Session, ai_on: None, role: Role
) -> None:
    pipeline, release_id = _pipeline(db)
    _as(db_client, db, pipeline.workspace.id, role)
    before = table_counts(db)

    read = await db_client.get(_url(release_id))
    write = await db_client.post(_url(release_id), headers=ORIGIN)

    assert read.status_code == 200
    assert read.json() == {"enabled": True, "in_progress": False, "notes": None}
    assert write.status_code == 403
    assert table_counts(db) == before


async def test_another_workspaces_release_is_not_found(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    _, release_id = _pipeline(db)
    _as(db_client, db, make_workspace(db).id, Role.ADMIN)
    before = table_counts(db)

    assert (await db_client.get(_url(release_id))).status_code == 404
    assert (await db_client.post(_url(release_id), headers=ORIGIN)).status_code == 404
    assert table_counts(db) == before


async def test_a_request_with_ai_disabled_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    pipeline, release_id = _pipeline(db)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)
    before = table_counts(db)

    response = await db_client.post(_url(release_id), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ai_disabled"
    assert table_counts(db) == before
    assert _jobs(db, release_id) == []


async def test_a_cross_origin_request_is_refused(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, release_id = _pipeline(db)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)

    response = await db_client.post(_url(release_id), headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert _jobs(db, release_id) == []


async def test_the_newest_draft_is_shown_ok_then_unavailable(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, release_id = _pipeline(db)
    workspace_id = pipeline.workspace.id
    _as(db_client, db, workspace_id, Role.VIEWER)
    ai_release_notes.insert_notes(
        db,
        workspace_id,
        release_id=release_id,
        provider="anthropic",
        model_id="m",
        analysis_version=1,
        notes=ReleaseNotes(title="v1.2", summary="Faster login.", highlights=["a", "b"]),
    )
    db.flush()

    ok = (await db_client.get(_url(release_id))).json()["notes"]

    assert (ok["status"], ok["title"], ok["summary"], ok["highlights"]) == (
        "ok",
        "v1.2",
        "Faster login.",
        ["a", "b"],
    )
    assert ok["error_code"] is None and ok["release_id"] == str(release_id)

    db.add(
        AIReleaseNotes(
            workspace_id=workspace_id,
            release_id=release_id,
            status=AIReportStatus.UNAVAILABLE.value,
            error_code="timeout",
            model_provider="anthropic",
            model_id="m",
            analysis_version=1,
            created_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    db.flush()

    unavailable = (await db_client.get(_url(release_id))).json()["notes"]

    assert (unavailable["status"], unavailable["error_code"]) == ("unavailable", "timeout")
    assert unavailable["title"] is None and unavailable["highlights"] is None
