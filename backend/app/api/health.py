"""Liveness and readiness of ReleaseGuard itself, at the root (outside ``/api/v1``) for container
health checks. Public: no session needed.
"""

from typing import Literal

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import BaseModel

from app.api.deps import DbSession
from app.core.errors import ServiceUnavailableError
from app.schemas.errors import ErrorResponse
from app.services.health_service import database_is_ready
from app.services.metrics_service import render_metrics

router = APIRouter(tags=["ops"])


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/healthz", summary="Liveness: the process is up")
def healthz() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/readyz",
    summary="Readiness: the database is reachable",
    responses={503: {"model": ErrorResponse, "description": "The database is unreachable."}},
)
def readyz(request: Request) -> HealthResponse:
    if not database_is_ready(request.app.state.engine):
        raise ServiceUnavailableError()
    return HealthResponse()


# Private (SCRUM-98): at the root, never under /api, which Caddy publishes (the proxy also
# answers 404 on /metrics), so only the compose network reaches it. It isn't part of the API
# contract, so it stays out of OpenAPI; the /api/v1 security sweeps lose nothing.
@router.get("/metrics", include_in_schema=False)
def metrics(db: DbSession) -> Response:
    return Response(render_metrics(db), media_type=CONTENT_TYPE_LATEST)
