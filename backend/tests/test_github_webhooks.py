"""``POST /github/webhooks`` (SCRUM-45): signature checked before parsing, delivery-id
idempotency, exact run matching, and no backwards moves.
"""

import hashlib
import hmac
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.models import Deployment, DeploymentEvent, Environment, WebhookDelivery
from app.models.enums import DeploymentStatus, IntegrationStatus
from app.services import deployment_service
from tests.conftest import build_app, client_for
from tests.factories import Pipeline, make_deployment, make_pipeline
from tests.snapshots import table_counts

SECRET = "whsec-test-secret"  # noqa: S105 (test fixture)
URL = "/api/v1/github/webhooks"
RUN_ID = 555


@pytest.fixture
async def hook(db: Session) -> AsyncIterator[AsyncClient]:
    app = build_app(github_webhook_secret=SECRET)
    app.dependency_overrides[get_db] = lambda: db
    async with client_for(app) as client:
        yield client


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _deploying(db: Session, pipeline: Pipeline | None = None) -> tuple[Pipeline, Deployment]:
    pipeline = pipeline or make_pipeline(db)
    deployment = make_deployment(
        db, pipeline.release, pipeline.environment, DeploymentStatus.DEPLOYING
    )
    deployment.workflow_run_id = RUN_ID
    db.flush()
    return pipeline, deployment


def _event(
    pipeline: Pipeline,
    deployment: Deployment,
    *,
    action: str = "completed",
    conclusion: str | None = "success",
    **overrides: Any,
) -> dict[str, Any]:
    assert pipeline.integration is not None
    event: dict[str, Any] = {
        "action": action,
        "workflow_run": {
            "id": RUN_ID,
            "display_title": deployment_service.run_name(deployment.id),
            "path": ".github/workflows/deploy.yml",
            "status": "completed" if action == "completed" else "in_progress",
            "conclusion": conclusion,
            "html_url": f"https://github.com/octo/repo/actions/runs/{RUN_ID}",
        },
        "repository": {"id": pipeline.application.repository_id},
        "installation": {"id": pipeline.integration.installation_id},
    }
    for key, value in overrides.items():
        if key in event["workflow_run"]:
            event["workflow_run"][key] = value
        else:
            event[key] = value
    return event


async def _post(
    client: AsyncClient,
    payload: dict[str, Any] | bytes,
    *,
    delivery: str | None = None,
    event: str = "workflow_run",
    signature: str | None = None,
) -> Any:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery or str(uuid.uuid4()),
        "X-Hub-Signature-256": signature if signature is not None else _sign(body),
        "Content-Type": "application/json",
    }
    return await client.post(URL, content=body, headers=headers)


def _fresh(db: Session, deployment: Deployment) -> Deployment:
    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    return row


def _event_count(db: Session, deployment: Deployment) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(DeploymentEvent)
            .where(DeploymentEvent.deployment_id == deployment.id)
        )
        or 0
    )


# --- Signature ----------------------------------------------------------------------------


async def test_a_successful_run_moves_the_deployment_to_verifying(
    db: Session, hook: AsyncClient
) -> None:
    pipeline, deployment = _deploying(db)

    response = await _post(hook, _event(pipeline, deployment))

    assert response.status_code == 200, response.text
    assert response.json() == {"outcome": "applied"}
    assert _fresh(db, deployment).status == "verifying"
    environment = db.get(Environment, pipeline.environment.id)
    assert environment is not None and environment.current_deployment_id == deployment.id
    event = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    ).one()
    assert (event.source, event.details["conclusion"]) == ("webhook", "success")


@pytest.mark.parametrize(
    "signature",
    [
        pytest.param("", id="missing"),
        pytest.param("sha256=" + "0" * 64, id="wrong"),
        pytest.param(_sign(b"other body"), id="other-body"),
        pytest.param(_sign(b"x", "other-secret").removeprefix("sha256="), id="no-prefix"),
        pytest.param("sha1=abc", id="sha1"),
    ],
)
async def test_a_bad_signature_is_refused_before_anything_is_read(
    db: Session, hook: AsyncClient, signature: str
) -> None:
    pipeline, deployment = _deploying(db)
    before = table_counts(db)

    response = await _post(hook, _event(pipeline, deployment), signature=signature)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_signature"
    assert _fresh(db, deployment).status == "deploying"
    assert table_counts(db) == before


async def test_a_signature_over_unparseable_bytes_is_still_checked_first(
    hook: AsyncClient,
) -> None:
    response = await _post(hook, b"{not json", signature="sha256=" + "1" * 64)
    assert response.status_code == 401


async def test_without_a_configured_secret_every_delivery_is_refused(db: Session) -> None:
    app = build_app()  # no GITHUB_WEBHOOK_SECRET
    app.dependency_overrides[get_db] = lambda: db
    pipeline, deployment = _deploying(db)
    body = json.dumps(_event(pipeline, deployment)).encode()
    async with client_for(app) as client:
        # Even a body "signed" with an empty key.
        empty_key = "sha256=" + hmac.new(b"", body, hashlib.sha256).hexdigest()
        response = await _post(client, body, signature=empty_key)
    assert response.status_code == 401
    assert _fresh(db, deployment).status == "deploying"


async def test_a_signed_delivery_without_its_headers_is_refused(hook: AsyncClient) -> None:
    body = b"{}"
    response = await hook.post(URL, content=body, headers={"X-Hub-Signature-256": _sign(body)})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_delivery"


async def test_an_oversized_body_is_refused(hook: AsyncClient) -> None:
    body = b"x" * (1024 * 1024 + 1)
    response = await _post(hook, body)
    assert response.status_code == 413


# --- Idempotency and ignored events ---------------------------------------------------------


async def test_a_duplicate_delivery_does_nothing(db: Session, hook: AsyncClient) -> None:
    pipeline, deployment = _deploying(db)
    payload = _event(pipeline, deployment, conclusion="failure")
    delivery = str(uuid.uuid4())

    first = await _post(hook, payload, delivery=delivery)
    after_first = table_counts(db)
    second = await _post(hook, payload, delivery=delivery)

    assert table_counts(db) == after_first

    assert first.json() == {"outcome": "applied"}
    assert second.status_code == 200
    assert second.json() == {"outcome": "duplicate"}
    assert _event_count(db, deployment) == 1
    stored = db.get(WebhookDelivery, delivery)
    assert stored is not None and stored.outcome == "applied" and stored.processed_at is not None


async def test_other_events_and_runs_are_ignored(db: Session, hook: AsyncClient) -> None:
    pipeline, deployment = _deploying(db)

    other_event = await _post(hook, {"zen": "hi"}, event="ping")
    ci_run = await _post(hook, _event(pipeline, deployment, display_title="CI on main"))
    unknown = await _post(
        hook, _event(pipeline, deployment, display_title=f"deploy-{uuid.uuid4()}")
    )
    malformed = await _post(hook, {"action": "completed"})

    assert [r.json()["outcome"] for r in (other_event, ci_run, unknown, malformed)] == [
        "ignored_event",
        "unmatched",
        "unmatched",
        "malformed",
    ]
    assert _fresh(db, deployment).status == "deploying"


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"repository": {"id": 1}}, id="repository"),
        pytest.param({"installation": {"id": 1}}, id="installation"),
        pytest.param({"installation": None}, id="no-installation"),
        pytest.param({"path": ".github/workflows/ci.yml"}, id="workflow"),
        pytest.param({"id": RUN_ID + 1}, id="run-id"),
    ],
)
async def test_a_run_that_does_not_match_its_deployment_is_ignored(
    db: Session, hook: AsyncClient, override: dict[str, Any]
) -> None:
    pipeline, deployment = _deploying(db)

    response = await _post(hook, _event(pipeline, deployment, **override))

    assert response.json() == {"outcome": "mismatch"}
    assert _fresh(db, deployment).status == "deploying"


async def test_a_disconnected_installation_no_longer_moves_deployments(
    db: Session, hook: AsyncClient
) -> None:
    pipeline, deployment = _deploying(db)
    assert pipeline.integration is not None
    pipeline.integration.status = IntegrationStatus.DISCONNECTED.value
    db.flush()

    response = await _post(hook, _event(pipeline, deployment))

    assert response.json() == {"outcome": "mismatch"}


async def test_the_workflow_path_may_carry_its_ref(db: Session, hook: AsyncClient) -> None:
    pipeline, deployment = _deploying(db)
    payload = _event(pipeline, deployment, path=".github/workflows/deploy.yml@refs/heads/main")
    response = await _post(hook, payload)
    assert response.json() == {"outcome": "applied"}


# --- Results and ordering -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("conclusion", "error_code"),
    [
        ("failure", "run_failed"),
        ("timed_out", "run_failed"),
        ("cancelled", "run_cancelled"),
        ("something-new", "run_failed"),
    ],
)
async def test_an_unsuccessful_run_fails_the_deployment(
    db: Session, hook: AsyncClient, conclusion: str, error_code: str
) -> None:
    pipeline, deployment = _deploying(db)

    await _post(hook, _event(pipeline, deployment, conclusion=conclusion))

    row = _fresh(db, deployment)
    assert (row.status, row.error_code) == ("failed", error_code)
    assert row.finished_at is not None


async def test_progress_events_change_nothing(db: Session, hook: AsyncClient) -> None:
    pipeline, deployment = _deploying(db)
    for action in ("requested", "in_progress"):
        response = await _post(hook, _event(pipeline, deployment, action=action, conclusion=None))
        assert response.json() == {"outcome": "noted"}
    assert _event_count(db, deployment) == 0


async def test_out_of_order_events_never_move_a_deployment_backwards(
    db: Session, hook: AsyncClient
) -> None:
    pipeline, deployment = _deploying(db)
    await _post(hook, _event(pipeline, deployment))  # completed → verifying
    before = table_counts(db)

    late_progress = await _post(
        hook, _event(pipeline, deployment, action="in_progress", conclusion=None)
    )
    second_completed = await _post(hook, _event(pipeline, deployment, conclusion="failure"))

    assert late_progress.json() == {"outcome": "noted"}
    assert second_completed.json() == {"outcome": "ignored_state"}
    assert _fresh(db, deployment).status == "verifying"
    assert _event_count(db, deployment) == 1
    # Only the two deliveries are recorded (for de-duplication); nothing else is written.
    after = table_counts(db)
    assert after.pop("webhook_deliveries") == before.pop("webhook_deliveries") + 2
    assert after == before
