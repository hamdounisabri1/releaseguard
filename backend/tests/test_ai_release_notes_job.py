"""The ``ai_release_notes`` job and its storage (SCRUM-141)."""

import json
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import AIReleaseNotes, Job, Release
from app.repositories import ai_release_notes
from app.schemas.ai import ReleaseNotes
from app.schemas.jobs import JobKind, ReleaseJobPayload
from app.services.ai.providers import AnthropicProvider
from app.services.ai.service import AIService
from app.services.jobs import enqueue
from app.worker.handlers.ai import ai_release_notes_spec
from app.worker.registry import build_registry
from app.worker.runner import ClaimedJob, JobContext, JobSpec
from tests.factories import Pipeline, make_pipeline, make_release, make_workspace
from tests.github_fakes import make_client
from tests.snapshots import table_counts
from tests.test_ai_service import StubClient, _reply

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)

GOOD = json.dumps(
    {
        "title": "Faster checkout",
        "summary": "This release speeds up the checkout page.",
        "highlights": ["Cached prices", "Fewer queries"],
    }
)


def _spec(client: StubClient) -> JobSpec:
    provider = AnthropicProvider("key", "claude-test", 30, client=client)
    return ai_release_notes_spec(AIService(provider), provider="anthropic", model_id="claude-test")


def _job(
    workspace_id: uuid.UUID | None, release_id: uuid.UUID, *, created_at: datetime | None = None
) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.AI_RELEASE_NOTES,
        workspace_id=workspace_id,
        payload=ReleaseJobPayload(release_id=release_id).model_dump(mode="json"),
        attempt=1,
        max_attempts=3,
        created_at=created_at,
    )


async def _run(
    db: Session,
    spec: JobSpec,
    workspace_id: uuid.UUID | None,
    release_id: uuid.UUID,
    *,
    created_at: datetime | None = None,
) -> None:
    job = _job(workspace_id, release_id, created_at=created_at)
    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=NOW))


def _rows(db: Session, release: Release) -> list[AIReleaseNotes]:
    return list(db.scalars(select(AIReleaseNotes).where(AIReleaseNotes.release_id == release.id)))


def _prompt(client: StubClient) -> str:
    (call,) = client.calls
    return str(call["messages"][0]["content"])


def _sample(pipeline: Pipeline) -> Release:
    release = pipeline.release
    release.release_notes = "CI notes: cache the prices"
    return release


# --- The job ---


async def test_notes_are_drafted_from_the_stored_release_and_stored(db: Session) -> None:
    pipeline = make_pipeline(db)
    earlier = make_release(db, pipeline.application, version="0.9.0")
    earlier.created_at = NOW - timedelta(days=2)
    release = _sample(pipeline)
    release.created_at = NOW - timedelta(days=1)
    release.version = "1.0.0"
    db.flush()
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client), pipeline.workspace.id, release.id)

    (row,) = _rows(db, release)
    assert (row.status, row.error_code) == ("ok", None)
    assert (row.title, row.summary) == (
        "Faster checkout",
        "This release speeds up the checkout page.",
    )
    assert row.highlights_json == ["Cached prices", "Fewer queries"]
    assert (row.model_provider, row.model_id) == ("anthropic", "claude-test")
    prompt = _prompt(client)
    assert "1.0.0" in prompt
    assert "0.9.0" in prompt
    assert "CI notes: cache the prices" in prompt


async def test_the_first_release_of_an_application_has_no_previous_version(db: Session) -> None:
    pipeline = make_pipeline(db)
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client), pipeline.workspace.id, pipeline.release.id)

    assert len(_rows(db, pipeline.release)) == 1
    assert len(client.calls) == 1


async def test_a_provider_error_stores_an_unavailable_row_with_its_code(db: Session) -> None:
    pipeline = make_pipeline(db)
    client = StubClient(_reply(None))

    await _run(db, _spec(client), pipeline.workspace.id, pipeline.release.id)

    (row,) = _rows(db, pipeline.release)
    assert (row.status, row.error_code) == ("unavailable", "empty")
    assert (row.title, row.summary, row.highlights_json) == (None, None, None)


async def test_output_that_is_not_the_schema_is_stored_as_invalid_output(db: Session) -> None:
    pipeline = make_pipeline(db)

    await _run(
        db, _spec(StubClient(_reply('{"title": "x"}'))), pipeline.workspace.id, pipeline.release.id
    )

    (row,) = _rows(db, pipeline.release)
    assert (row.status, row.error_code) == ("unavailable", "invalid_output")


async def test_a_release_of_another_workspace_or_a_missing_one_is_skipped(db: Session) -> None:
    pipeline = make_pipeline(db)
    other = make_workspace(db)
    client = StubClient(_reply(GOOD))
    before = table_counts(db)

    await _run(db, _spec(client), other.id, pipeline.release.id)
    await _run(db, _spec(client), pipeline.workspace.id, uuid.uuid4())

    assert client.calls == []
    assert _rows(db, pipeline.release) == []
    assert table_counts(db) == before


async def test_a_job_without_a_workspace_is_refused(db: Session) -> None:
    pipeline = make_pipeline(db)

    with pytest.raises(ValueError, match="workspace"):
        await _run(db, _spec(StubClient(_reply(GOOD))), None, pipeline.release.id)


def test_a_dead_job_stores_an_unavailable_row_and_nothing_else(db: Session) -> None:
    pipeline = make_pipeline(db)
    spec = _spec(StubClient(_reply(GOOD)))
    before = table_counts(db)
    assert spec.on_dead is not None

    spec.on_dead(db, _job(pipeline.workspace.id, pipeline.release.id))

    (row,) = _rows(db, pipeline.release)
    assert (row.status, row.error_code) == ("unavailable", "provider_error")
    assert (row.model_provider, row.model_id) == ("anthropic", "claude-test")
    skip = "ai_release_notes"
    assert {k: v for k, v in table_counts(db).items() if k != skip} == {
        k: v for k, v in before.items() if k != skip
    }


def _stored_ok(db: Session, release: Release) -> AIReleaseNotes:
    return ai_release_notes.insert_notes(
        db,
        release.workspace_id,
        release_id=release.id,
        provider="anthropic",
        model_id="claude-test",
        analysis_version=1,
        notes=ReleaseNotes(title="t", summary="s", highlights=["h"]),
    )


async def test_a_row_an_earlier_attempt_stored_ends_the_job_and_the_dead_hook(
    db: Session,
) -> None:
    pipeline = make_pipeline(db)
    stored = _stored_ok(db, pipeline.release)
    client = StubClient(_reply(GOOD))
    spec = _spec(client)
    job = _job(pipeline.workspace.id, pipeline.release.id, created_at=stored.created_at)

    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=NOW))
    assert spec.on_dead is not None
    spec.on_dead(db, job)

    assert client.calls == []
    assert _rows(db, pipeline.release) == [stored]


async def test_a_row_older_than_the_job_does_not_stop_new_notes(db: Session) -> None:
    pipeline = make_pipeline(db)
    stored = _stored_ok(db, pipeline.release)
    client = StubClient(_reply(GOOD))
    later = stored.created_at + timedelta(seconds=1)

    await _run(db, _spec(client), pipeline.workspace.id, pipeline.release.id, created_at=later)

    assert len(client.calls) == 1
    assert len(_rows(db, pipeline.release)) == 2


async def test_a_job_enqueued_after_a_row_in_the_same_transaction_still_drafts(
    db: Session,
) -> None:
    # Regression: a job's created_at was the transaction's start (`now()`), so a request whose
    # transaction began before an earlier job's row was written enqueued a job that took that
    # row for its own and skipped the model. created_at is now the insert's own clock.
    pipeline = make_pipeline(db)
    stored = _stored_ok(db, pipeline.release)  # created_at = this transaction's start
    job_id = enqueue(
        db,
        pipeline.workspace.id,
        JobKind.AI_RELEASE_NOTES,
        ReleaseJobPayload(release_id=pipeline.release.id),
        dedupe_key=f"ai_release_notes:{pipeline.release.id}:{uuid.uuid4().hex}",
    )
    job_row = db.get(Job, job_id)
    assert job_row is not None and job_row.created_at > stored.created_at
    client = StubClient(_reply(GOOD))

    await _run(
        db, _spec(client), pipeline.workspace.id, pipeline.release.id, created_at=job_row.created_at
    )

    assert len(client.calls) == 1
    assert len(_rows(db, pipeline.release)) == 2


# --- Storage ---


def test_empty_highlights_are_stored_as_an_empty_list(db: Session) -> None:
    pipeline = make_pipeline(db)

    row = ai_release_notes.insert_notes(
        db,
        pipeline.workspace.id,
        release_id=pipeline.release.id,
        provider="anthropic",
        model_id="m",
        analysis_version=1,
        notes=ReleaseNotes(title="t", summary="s", highlights=[]),
    )
    db.refresh(row)

    assert row.highlights_json == []
    assert (
        ai_release_notes.latest_for_release(db, pipeline.workspace.id, pipeline.release.id) == row
    )


@pytest.mark.parametrize(
    ("with_notes", "code"),
    [(True, "timeout"), (False, "logs_unavailable"), (False, "nonsense")],
)
def test_a_misplaced_or_unknown_code_is_refused_before_anything_is_written(
    db: Session, with_notes: bool, code: str
) -> None:
    pipeline = make_pipeline(db)
    notes = ReleaseNotes(title="t", summary="s", highlights=[]) if with_notes else None

    with pytest.raises(ValueError):
        ai_release_notes.insert_notes(
            db,
            pipeline.workspace.id,
            release_id=pipeline.release.id,
            provider="anthropic",
            model_id="m",
            analysis_version=1,
            notes=notes,
            error_code=code,  # type: ignore[arg-type]
        )

    assert _rows(db, pipeline.release) == []


def test_a_release_of_another_workspace_cannot_be_referenced(db: Session) -> None:
    pipeline = make_pipeline(db)
    other = make_workspace(db)

    with (
        pytest.raises(IntegrityError, match="fk_ai_release_notes_release_id_releases"),
        db.begin_nested(),
    ):
        ai_release_notes.insert_notes(
            db,
            other.id,
            release_id=pipeline.release.id,
            provider="anthropic",
            model_id="m",
            analysis_version=1,
            notes=None,
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ai_release_notes SET model_id = 'x'",
        "DELETE FROM ai_release_notes",
        "TRUNCATE ai_release_notes",
    ],
)
def test_stored_notes_are_append_only(db: Session, statement: str) -> None:
    pipeline = make_pipeline(db)
    _stored_ok(db, pipeline.release)

    with pytest.raises(DBAPIError, match="append-only"), db.begin_nested():
        db.execute(text(statement))


# --- Registry ---


def _settings(**overrides: Any) -> Settings:
    return Settings(site_origin="http://testserver", database_url="postgresql://x", **overrides)


@pytest.mark.parametrize("with_github", [False, True])
def test_the_notes_job_is_registered_only_when_ai_is_enabled(with_github: bool) -> None:
    client = make_client() if with_github else None

    assert JobKind.AI_RELEASE_NOTES not in build_registry(_settings(), client)
    assert JobKind.AI_RELEASE_NOTES not in build_registry(_settings(ai_api_key="   "), client)
    assert JobKind.AI_RELEASE_NOTES in build_registry(_settings(ai_api_key="test-key"), client)
