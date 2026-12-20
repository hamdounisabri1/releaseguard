"""Job kinds and their payloads, shared by the API (which enqueues) and the worker (which runs).

Kinds aren't a CHECK constraint on purpose: a new kind needs a handler, not a migration. A
worker claims only the kinds it has handlers for, so a job waits until a worker that knows it
runs.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class JobKind(StrEnum):
    VERIFY_GITHUB_INSTALLATION = "github.verify_installation"
    # Enqueued by the manifest callback (SCRUM-130); the worker converts the code (SCRUM-143).
    CONVERT_GITHUB_APP_MANIFEST = "github.convert_app_manifest"
    # Enqueued when an installation turns active (and, from SCRUM-115, on a manual refresh).
    SYNC_GITHUB_REPOSITORIES = "github.sync_repositories"
    # Enqueued by ``deployment_service`` when a deployment enters Queued / Verifying.
    DISPATCH_DEPLOYMENT = "deployment.dispatch"
    VERIFY_DEPLOYMENT = "deployment.verify"
    # Enqueued by the reconcile sweep for a Deploying deployment that went quiet.
    RECONCILE_RUN = "deployment.reconcile_run"
    # Enqueued by ``setup_pr_service.request_setup_pr`` (SCRUM-119).
    OPEN_SETUP_PR = "github.open_setup_pr"
    # Enqueued by the ``refresh_setup_prs`` sweep for a setup pull request still open (SCRUM-120).
    REFRESH_SETUP_PR = "github.refresh_setup_pr"
    # Enqueued by the ``health_checks_due`` sweep for an environment whose check is due (SCRUM-68).
    HEALTH_CHECK = "health.check"
    # Enqueued by ``deployment_service`` when a deployment becomes Failed or Unhealthy and AI is
    # enabled (SCRUM-86). Read-only: it only stores a report, never touches the deployment.
    AI_ANALYSIS = "ai_analysis"
    # Release notes for one release (SCRUM-141); enqueued by the endpoint of SCRUM-142.
    AI_RELEASE_NOTES = "ai_release_notes"


class JobPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VerifyInstallationPayload(JobPayload):
    integration_id: uuid.UUID


class ConvertAppManifestPayload(JobPayload):
    registration_id: uuid.UUID


class SyncRepositoriesPayload(JobPayload):
    integration_id: uuid.UUID


class OpenSetupPullRequestPayload(JobPayload):
    setup_pull_request_id: uuid.UUID
    # The request this job serves: only that request's row is written.
    request_count: int


class RefreshSetupPullRequestPayload(JobPayload):
    setup_pull_request_id: uuid.UUID
    # The pull request this job checks: a request that opened another one makes it stale.
    pr_number: int


class HealthCheckPayload(JobPayload):
    environment_id: uuid.UUID
    # A one-off test of the URL (SCRUM-126): stored as a ``test`` row, never changes the health.
    test: bool = False


class DeploymentJobPayload(JobPayload):
    deployment_id: uuid.UUID


class ReleaseJobPayload(JobPayload):
    release_id: uuid.UUID


class VerifyDeploymentPayload(DeploymentJobPayload):
    """The job ``transition()`` enqueues carries only ``deployment_id``: its first check sets the
    deadline. Each follow-up check repeats it and counts on from ``sequence``.
    """

    deadline: datetime | None = None
    sequence: int = 0
