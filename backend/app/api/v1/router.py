"""The ``/api/v1`` router. Each area gets its own module in this package (``auth.py``,
``applications.py``, ``deployments.py``, …) and is included here as it is built.
"""

from fastapi import APIRouter

from app.api.v1 import (
    applications,
    approvals,
    audit_logs,
    auth,
    dashboard,
    deployments,
    environments,
    github,
    integrations,
    members,
    releases,
    rollbacks,
    system,
    workspace,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(approvals.router)
api_router.include_router(audit_logs.router)
api_router.include_router(auth.router)
api_router.include_router(auth.setup_router)
api_router.include_router(applications.router)
api_router.include_router(dashboard.router)
api_router.include_router(deployments.router)
api_router.include_router(environments.router)
api_router.include_router(github.router)
api_router.include_router(integrations.router)
api_router.include_router(members.router)
api_router.include_router(releases.router)
api_router.include_router(rollbacks.router)
api_router.include_router(system.router)
api_router.include_router(workspace.router)
