"""``/environments/{id}``: read one environment; Admins edit its health timing and policy."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.models.enums import HealthCheckKind
from app.schemas.environments import (
    EnvironmentOut,
    EnvironmentUpdate,
    HealthCheckOut,
    HealthCheckQueuedOut,
    HealthTestOut,
    HealthTestQueuedOut,
)
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import environment_service, health_check_service
from app.services.auth_service import Principal

router = APIRouter(
    prefix="/environments",
    tags=["environments"],
    responses={
        **UNAUTHORIZED_RESPONSE,
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
    },
)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Configurer = Annotated[Principal, Depends(require_capability(Capability.CONFIGURE_ENVIRONMENTS))]


@router.get("/{environment_id}", summary="One environment")
def get_environment(environment_id: uuid.UUID, principal: Viewer, db: DbSession) -> EnvironmentOut:
    return EnvironmentOut.model_validate(
        environment_service.get_environment(db, principal, environment_id)
    )


@router.post(
    "/{environment_id}/health/check-now",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Check the health URL now (Admin)",
    description="Queues one `health.check` job and returns at once; the worker's result is a "
    "new row in the environment's check history. A call while one is already waiting queues "
    "nothing (`queued: false`). 409 `health_url_missing` without a health URL, "
    "409 `application_archived`.",
    responses={409: {"model": ErrorResponse, "description": "No health URL, or archived."}},
)
def check_environment_now(
    environment_id: uuid.UUID, principal: Configurer, db: DbSession
) -> HealthCheckQueuedOut:
    return HealthCheckQueuedOut(
        queued=health_check_service.request_check_now(db, principal, environment_id)
    )


@router.post(
    "/{environment_id}/health/test",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Test the health URL (Admin)",
    description="Queues one test request to the environment's health URL through the SSRF "
    "guard and returns at once. The worker stores the result as a `test` check, readable at "
    "`GET /environments/{id}/health/test`; a test never changes the environment's health "
    "status. A call while a check is already waiting queues nothing (`queued: false`). "
    "409 `health_url_missing` without a health URL, 409 `application_archived`.",
    responses={409: {"model": ErrorResponse, "description": "No health URL, or archived."}},
)
def test_environment_health(
    environment_id: uuid.UUID, principal: Configurer, db: DbSession
) -> HealthTestQueuedOut:
    requested_at = datetime.now(UTC)
    return HealthTestQueuedOut(
        queued=health_check_service.request_test(db, principal, environment_id),
        requested_at=requested_at,
    )


@router.get(
    "/{environment_id}/health/test",
    summary="The last health URL test",
    description="The newest test result (`pass`, `fail` or `blocked`, with the HTTP status, "
    "the response time and a reason code), or `null` when none was made yet.",
)
def get_last_health_test(
    environment_id: uuid.UUID, principal: Viewer, db: DbSession
) -> HealthTestOut | None:
    row = health_check_service.get_last_test(db, principal, environment_id)
    return None if row is None else HealthTestOut.model_validate(row)


@router.get(
    "/{environment_id}/health-checks",
    summary="Health check history",
    description="Scheduled and verification checks, newest first (`limit` 1 to 100, default "
    "50). Test checks are left out unless `kind=test`. `deployment_id` keeps the checks "
    "stamped with that deployment: its verification checks plus the scheduled checks taken "
    "while it was the environment's current deployment (add `kind=verification` for its "
    "verification checks only).",
)
def list_health_checks(
    environment_id: uuid.UUID,
    principal: Viewer,
    db: DbSession,
    kind: HealthCheckKind | None = None,
    deployment_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[HealthCheckOut]:
    rows = health_check_service.list_checks(
        db, principal, environment_id, kind=kind, deployment_id=deployment_id, limit=limit
    )
    return [HealthCheckOut.model_validate(row) for row in rows]


@router.patch(
    "/{environment_id}",
    summary="Edit health URL, health-check timing and policy (Admin)",
    description="Only the fields sent change; `policy` is merged field by field. "
    "`promote_from_environment_id` must be another environment of the same application and "
    "must not create a cycle (422 `invalid_policy`). `health_url` (`null` clears it) must be "
    "an http or https URL that passes the SSRF guard (no credentials, no localhost, no "
    "private, loopback, link-local or multicast address, unless the server allows private "
    "health URLs for local development); otherwise 422 `health_url_not_allowed` with "
    "`details.reason`. Changing it resets the health status to `unknown`; the worker resolves "
    "the host again before every request.",
    responses={409: {"model": ErrorResponse, "description": "The application is archived."}},
)
def update_environment(
    environment_id: uuid.UUID,
    body: EnvironmentUpdate,
    principal: Configurer,
    db: DbSession,
    request: Request,
) -> EnvironmentOut:
    allow_private = request.app.state.settings.health_check_allow_private
    return EnvironmentOut.model_validate(
        environment_service.update_environment(
            db, principal, environment_id, body, allow_private_health_urls=allow_private
        )
    )
