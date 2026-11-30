"""GitHub webhook intake (SCRUM-45). The route has already checked the HMAC signature.

1. Record ``X-GitHub-Delivery``: a delivery seen before does nothing (idempotency).
2. Only ``workflow_run`` events are read; ``run-name`` ``deploy-<deployment_id>`` names the
   deployment.
3. The run must match that deployment exactly: the workspace's **active** installation, the
   application's repository id, its deploy workflow path and the dispatched run id. Anything
   else is logged and ignored.
4. A ``completed`` run moves a **Deploying** deployment on. Any other state (an out-of-order
   or repeated event) is ignored: the state machine never moves backwards.

Everything is one transaction, committed here; the response is 200 whatever the outcome, so
GitHub doesn't redeliver events we chose to ignore. No outbound calls (ADR-0001).
"""

import re
import uuid
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models import Deployment
from app.models.enums import DeploymentStatus, EventSource
from app.repositories import applications as application_repository
from app.repositories import integrations as integration_repository
from app.repositories import releases as release_repository
from app.repositories import run_tracking
from app.schemas.github import WorkflowRunEvent
from app.services import deployment_service

logger = get_logger(__name__)

_RUN_NAME = re.compile(r"^deploy-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


def _workflow_path(path: str) -> str:
    # GitHub may append the ref (`.github/workflows/deploy.yml@refs/heads/main`).
    return path.split("@", 1)[0]


def _mismatch(db: Session, deployment: Deployment, event: WorkflowRunEvent) -> str | None:
    """Why the run doesn't belong to the deployment, or ``None`` when it does."""
    workspace_id = deployment.workspace_id
    integration = integration_repository.get_active_github(db, workspace_id)
    if (
        integration is None
        or event.installation is None
        or event.installation.id != integration.installation_id
    ):
        return "installation"
    release = release_repository.get(db, workspace_id, deployment.release_id)
    application = (
        application_repository.get(db, workspace_id, release.application_id) if release else None
    )
    if application is None or application.repository_id != event.repository.id:
        return "repository"
    if _workflow_path(event.workflow_run.path) != application.deploy_workflow_path:
        return "workflow"
    if deployment.workflow_run_id != event.workflow_run.id:
        return "run_id"
    return None


def _process(db: Session, event_name: str, body: bytes, now: datetime) -> str:
    if event_name != "workflow_run":
        return "ignored_event"
    try:
        event = WorkflowRunEvent.model_validate_json(body)
    except ValidationError:
        return "malformed"
    match = _RUN_NAME.match(event.workflow_run.display_title)
    if match is None:
        return "unmatched"  # not one of our deploy runs (e.g. TaskFlow's ci.yml)
    deployment = run_tracking.get_deployment_for_update(db, uuid.UUID(match.group(1)))
    if deployment is None:
        return "unmatched"

    log = logger.bind(
        deployment_id=str(deployment.id),
        workspace_id=str(deployment.workspace_id),
        workflow_run_id=event.workflow_run.id,
    )
    reason = _mismatch(db, deployment, event)
    if reason is not None:
        log.warning("webhook run does not match its deployment", reason=reason)
        return "mismatch"
    if event.action != "completed":
        return "noted"
    if deployment.status != DeploymentStatus.DEPLOYING.value:
        log.info("webhook event ignored for the deployment's state", status=deployment.status)
        return "ignored_state"
    deployment_service.apply_run_result(
        db, deployment, event.workflow_run.conclusion, source=EventSource.WEBHOOK, now=now
    )
    log.info("run result applied", conclusion=event.workflow_run.conclusion)
    return "applied"


def handle_delivery(db: Session, delivery_id: str, event_name: str, body: bytes) -> str:
    """Process one signed delivery and commit. Returns the outcome."""
    if not run_tracking.record_delivery(db, delivery_id, event_name):
        db.rollback()
        return "duplicate"
    now = datetime.now(UTC)
    outcome = _process(db, event_name, body, now)
    run_tracking.finish_delivery(db, delivery_id, outcome, now)
    db.commit()
    return outcome
