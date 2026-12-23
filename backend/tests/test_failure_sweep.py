"""Failure paths that cross two mechanisms (SCRUM-104). The single-mechanism ones live in their
own files; ``docs/reports/failure-paths.md`` maps every scenario to its test.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.models import Job
from app.schemas.jobs import JobKind
from app.services import deployment_service
from tests.conftest import build_app, client_for
from tests.factories import make_pipeline
from tests.github_fakes import run_json, token_route
from tests.snapshots import table_counts
from tests.test_dispatch import (
    CONFIG,
    Clock,
    _dispatch_route,
    _fresh,
    _job,
    _queued,
    _runs_route,
    _worker,
)
from tests.test_github_webhooks import SECRET, _event, _event_count, _post
from tests.test_reconcile import QUIET, RUN_ID, _deploying, _reconcile, _run_route
from tests.test_rollback_failure_paths import _original_state, _queue_rollback, _world
from tests.test_rollback_failure_paths import _post as _request_rollback


@pytest.fixture
async def hook(db: Session) -> AsyncIterator[AsyncClient]:
    app = build_app(github_webhook_secret=SECRET)
    app.dependency_overrides[get_db] = lambda: db
    async with client_for(app) as client:
        yield client


def _jobs(db: Session, kind: JobKind, key: str) -> list[Job]:
    query = select(Job).where(Job.kind == kind.value, Job.dedupe_key.startswith(key))
    return list(db.scalars(query))


async def test_a_webhook_that_beats_the_stored_run_id_is_ignored_and_reconcile_recovers_the_run(
    db: Session, hook: AsyncClient, gh: respx.MockRouter
) -> None:
    pipeline = make_pipeline(db)
    deployment = _queued(db, pipeline)
    payload = _event(pipeline, deployment, id=RUN_ID)
    before = table_counts(db)

    early = await _post(hook, payload)

    assert early.json() == {"outcome": "mismatch"}
    row = _fresh(db, deployment)
    assert (row.status, row.workflow_run_id) == ("queued", None)
    after = table_counts(db)
    assert after.pop("webhook_deliveries") == before.pop("webhook_deliveries") + 1
    assert after == before

    assert deployment_service.record_dispatch(
        db,
        deployment.workspace_id,
        deployment.id,
        workflow_run_id=RUN_ID,
        workflow_url="https://github.com/octo/repo/actions/runs/1",
        now=datetime.now(UTC),
    )
    db.commit()
    assert _fresh(db, deployment).status == "deploying"
    route = _run_route(gh, pipeline)
    title = deployment_service.run_name(deployment.id)
    route.mock(return_value=httpx.Response(200, json=run_json(RUN_ID, title, conclusion="success")))

    await _reconcile(db, deployment, datetime.now(UTC) + QUIET + timedelta(minutes=1))

    assert route.call_count == 1
    assert _fresh(db, deployment).status == "verifying"
    # Only the missing run id blocked the first delivery: the same event now matches.
    assert (await _post(hook, payload)).json() == {"outcome": "ignored_state"}


async def test_a_webhook_after_reconcile_recovered_the_run_changes_nothing(
    db: Session, hook: AsyncClient, gh: respx.MockRouter
) -> None:
    pipeline, deployment = _deploying(db, timedelta(minutes=6))
    title = deployment_service.run_name(deployment.id)
    _run_route(gh, pipeline).mock(
        return_value=httpx.Response(200, json=run_json(RUN_ID, title, conclusion="success"))
    )
    await _reconcile(db, deployment, datetime.now(UTC))
    assert _fresh(db, deployment).status == "verifying"
    before = table_counts(db)

    late = await _post(hook, _event(pipeline, deployment, id=RUN_ID))

    assert late.json() == {"outcome": "ignored_state"}
    assert _fresh(db, deployment).status == "verifying"
    assert _event_count(db, deployment) == 1
    assert len(_jobs(db, JobKind.VERIFY_DEPLOYMENT, f"deployment.verify:{deployment.id}")) == 1
    after = table_counts(db)
    assert after.pop("webhook_deliveries") == before.pop("webhook_deliveries") + 1
    assert after == before


async def test_a_rollback_whose_dispatch_keeps_timing_out_fails_and_leaves_the_original(
    db: Session, db_client: AsyncClient, gh: respx.MockRouter
) -> None:
    world = _world(db)
    original = _original_state(db, world)
    rollback = await _queue_rollback(db_client, db, world)
    token_route(gh, world.pipeline.integration.installation_id)  # type: ignore[union-attr]
    dispatch = _dispatch_route(gh, world.pipeline).mock(side_effect=httpx.ConnectTimeout("slow"))
    _runs_route(gh, world.pipeline).mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    clock = Clock()
    worker = _worker(db, clock)

    await worker.run_once()
    for _ in range(4):
        clock.now += timedelta(seconds=CONFIG.backoff_max_seconds + 1)
        await worker.run_once()

    failed = _fresh(db, rollback)
    assert (failed.status, failed.error_code) == ("failed", "dispatch_failed")
    assert failed.workflow_run_id is None
    assert _job(db, rollback).status == "dead"
    assert dispatch.call_count == 15  # 3 tries inside each of the 5 attempts
    assert _original_state(db, world) == original

    again = await _request_rollback(db_client, world.production, world.good)
    assert again.status_code == 202, again.text
    assert again.json()["id"] != str(rollback.id)
    assert again.json()["rollback_of_deployment_id"] == str(world.bad_deployment.id)
