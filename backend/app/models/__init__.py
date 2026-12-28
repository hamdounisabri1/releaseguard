"""All ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.models.ai import AIFailureReport, AIReleaseNotes
from app.models.applications import Application, Environment, SetupPullRequest
from app.models.audit import AuditLog
from app.models.deployments import ApprovalDecision, Deployment, DeploymentEvent
from app.models.health import HealthCheck
from app.models.identity import (
    LoginAttempt,
    MemberInvite,
    SetupToken,
    User,
    UserSession,
    Workspace,
    WorkspaceMember,
)
from app.models.integrations import (
    InstallationRepository,
    Integration,
    WebhookDelivery,
    WorkerHeartbeat,
)
from app.models.jobs import Job
from app.models.releases import Release

__all__ = [
    "AIFailureReport",
    "AIReleaseNotes",
    "Application",
    "ApprovalDecision",
    "AuditLog",
    "Deployment",
    "DeploymentEvent",
    "Environment",
    "HealthCheck",
    "InstallationRepository",
    "Integration",
    "Job",
    "LoginAttempt",
    "MemberInvite",
    "Release",
    "SetupPullRequest",
    "SetupToken",
    "User",
    "UserSession",
    "WebhookDelivery",
    "WorkerHeartbeat",
    "Workspace",
    "WorkspaceMember",
]
