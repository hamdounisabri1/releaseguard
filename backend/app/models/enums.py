"""Values stored in status, type and role columns. Each one has a matching CHECK constraint
(built with ``app.db.base.check_in``), so the database and Python agree.
"""

from enum import StrEnum


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class MembershipStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class ApplicationStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class EnvironmentType(StrEnum):
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class HealthStatus(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


class HealthCheckKind(StrEnum):
    VERIFICATION = "verification"
    SCHEDULED = "scheduled"
    TEST = "test"


class HealthCheckOutcome(StrEnum):
    PASS = "pass"  # noqa: S105 (an outcome, not a password)
    FAIL = "fail"
    BLOCKED = "blocked"  # the SSRF guard refused the URL: no request was sent


class AIReportStatus(StrEnum):
    """``ok`` carries the analysis; ``unavailable`` records why there is none (``error_code``)."""

    OK = "ok"
    UNAVAILABLE = "unavailable"


class AIFailureCategory(StrEnum):
    BUILD = "build"
    TEST = "test"
    DEPENDENCY = "dependency"
    CONFIGURATION = "configuration"
    PERMISSIONS = "permissions"
    INFRASTRUCTURE = "infrastructure"
    NETWORK = "network"
    APPLICATION_STARTUP = "application_startup"
    HEALTH_CHECK = "health_check"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class AISeverity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
    CI = "ci"


class ReleaseSource(StrEnum):
    CI = "ci"
    MANUAL = "manual"


class OperationType(StrEnum):
    DEPLOY = "deploy"
    ROLLBACK = "rollback"


class DeploymentStatus(StrEnum):
    """Deployment states (guide §8). Only ``deployment_service.transition`` changes them."""

    AWAITING_APPROVAL = "awaiting_approval"
    QUEUED = "queued"
    DEPLOYING = "deploying"
    VERIFYING = "verifying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNHEALTHY = "unhealthy"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


# At most one deployment per environment in these states: the partial unique index
# ``deployments_one_active_per_env`` lists the same values.
ACTIVE_STATUSES: frozenset[DeploymentStatus] = frozenset(
    {DeploymentStatus.QUEUED, DeploymentStatus.DEPLOYING, DeploymentStatus.VERIFYING}
)


class ApprovalDecisionType(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class DeploymentErrorCode(StrEnum):
    DISPATCH_FAILED = "dispatch_failed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    RUN_NOT_FOUND = "run_not_found"


class EventSource(StrEnum):
    """Who moved a deployment: a person, the environment policy, a webhook or the worker."""

    USER = "user"
    POLICY = "policy"
    WEBHOOK = "webhook"
    WORKER = "worker"


class IntegrationProvider(StrEnum):
    GITHUB = "github"


class IntegrationStatus(StrEnum):
    """``pending`` until the worker confirms the installation with GitHub; ``invalid`` when it
    doesn't exist for our App; ``disconnected`` after an Admin removes it.
    """

    PENDING = "pending"
    ACTIVE = "active"
    INVALID = "invalid"
    DISCONNECTED = "disconnected"


# An installation in one of these states belongs to its workspace: no other workspace can link it,
# and the workspace can't link a second one.
LINKED_INTEGRATION_STATUSES: frozenset[IntegrationStatus] = frozenset(
    {IntegrationStatus.PENDING, IntegrationStatus.ACTIVE}
)


class SetupPullRequestStatus(StrEnum):
    """The setup pull request (SCRUM-119): ``requested`` while its worker job runs; ``opened``
    once GitHub has the pull request; ``needs_permission`` when the installation lacks a
    permission the setup needs (an Admin accepts it on GitHub, then retries); ``failed``
    otherwise (``error_code`` says why).
    """

    REQUESTED = "requested"
    OPENED = "opened"
    NEEDS_PERMISSION = "needs_permission"
    FAILED = "failed"


class PullRequestState(StrEnum):
    """The setup pull request's state on GitHub, as the worker last read it (SCRUM-120)."""

    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


class DeployMethod(StrEnum):
    """Which ``deploy.yml`` the setup pull request adds (``setup_templates.DEPLOY_METHODS``)."""

    SSH_COMPOSE = "ssh_compose"
    CUSTOM = "custom"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    DEAD = "dead"
