"""The GitHub App installation linked to a workspace, and idempotent webhook intake."""

import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, check_in, sql_values
from app.models._columns import CreatedAt, Timestamp, UuidPk
from app.models.enums import (
    LINKED_INTEGRATION_STATUSES,
    IntegrationProvider,
    IntegrationStatus,
)

# A linked (pending or active) installation belongs to exactly one workspace, and a workspace
# links at most one per provider. Disconnected or invalid rows stay as history.
INSTALLATION_LINKED = "uq_integrations_linked_installation_id"
WORKSPACE_PROVIDER_LINKED = "uq_integrations_linked_workspace_provider"
_LINKED = text(f"status IN ({sql_values(LINKED_INTEGRATION_STATUSES)})")


class Integration(Base):
    __tablename__ = "integrations"
    __table_args__ = (
        # Target of the composite FK from installation_repositories.
        UniqueConstraint("id", "workspace_id"),
        check_in("provider", IntegrationProvider),
        check_in("status", IntegrationStatus),
        CheckConstraint("installation_id > 0", name="installation_id"),
        # The OAuth code from the install callback lives only until the worker has checked it.
        CheckConstraint(
            f"oauth_code IS NULL OR status = '{IntegrationStatus.PENDING.value}'",
            name="oauth_code_pending",
        ),
        Index(INSTALLATION_LINKED, "installation_id", unique=True, postgresql_where=_LINKED),
        Index(
            WORKSPACE_PROVIDER_LINKED,
            "workspace_id",
            "provider",
            unique=True,
            postgresql_where=_LINKED,
        ),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    provider: Mapped[str] = mapped_column(
        String(20), server_default=IntegrationProvider.GITHUB.value
    )
    installation_id: Mapped[int] = mapped_column(BigInteger)
    # Filled by the worker once GitHub confirms the installation.
    account_login: Mapped[str | None] = mapped_column(String(100))
    permissions_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(20), server_default=IntegrationStatus.PENDING.value)
    # The install callback's OAuth code (SCRUM-113): the worker exchanges it once for a user
    # token to check that the Admin can access this installation, then clears it. Useless
    # without the App's client secret, which only the worker has; never returned by the API.
    oauth_code: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[CreatedAt]
    connected_at: Mapped[Timestamp | None]
    disconnected_at: Mapped[Timestamp | None]


class InstallationRepository(Base):
    """A repository the installation can access, as the worker last listed it (SCRUM-114): the
    picker for "Connect repository". Replaced as a whole on every sync, and removed when the
    integration is disconnected. Not a source of truth for an application's repository.
    """

    __tablename__ = "installation_repositories"
    __table_args__ = (
        ForeignKeyConstraint(
            ["integration_id", "workspace_id"],
            ["integrations.id", "integrations.workspace_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("integration_id", "github_repository_id"),
        CheckConstraint("github_repository_id > 0", name="github_repository_id"),
        Index("ix_installation_repositories_workspace_owner_name", "workspace_id", "owner", "name"),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    integration_id: Mapped[uuid.UUID]
    github_repository_id: Mapped[int] = mapped_column(BigInteger)
    owner: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(100))
    default_branch: Mapped[str] = mapped_column(String(255))
    private: Mapped[bool] = mapped_column(Boolean)
    archived: Mapped[bool] = mapped_column(Boolean)
    synced_at: Mapped[Timestamp]


class InstanceSettingName(StrEnum):
    """The instance settings that may be stored encrypted (ADR-0009)."""

    GITHUB_APP_ID = "github_app_id"
    GITHUB_APP_SLUG = "github_app_slug"
    GITHUB_APP_CLIENT_ID = "github_app_client_id"
    GITHUB_APP_CLIENT_SECRET = "github_app_client_secret"  # noqa: S105 (a name, not a secret)
    GITHUB_APP_PRIVATE_KEY = "github_app_private_key"
    GITHUB_WEBHOOK_SECRET = "github_webhook_secret"  # noqa: S105
    AI_API_KEY = "ai_api_key"


class InstanceSetting(Base):
    """One instance-level setting, AES-256-GCM encrypted (``app/core/crypto.py``).

    Not a tenant table: it belongs to the installation, not a workspace. The API never returns
    the value; ``name`` is the associated data of the ciphertext.
    """

    __tablename__ = "instance_settings"
    __table_args__ = (
        check_in("name", InstanceSettingName),
        CheckConstraint("octet_length(nonce) = 12", name="nonce_length"),
    )

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    key_id: Mapped[str] = mapped_column(String(16))
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[CreatedAt]


class GitHubAppRegistrationStatus(StrEnum):
    AWAITING_CALLBACK = "awaiting_callback"
    CONVERTING = "converting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


# At most one registration is being converted at a time (the worker owns it, SCRUM-143).
APP_REGISTRATION_CONVERTING = "uq_github_app_registrations_converting"


class GitHubAppRegistration(Base):
    """One run of the GitHub App manifest flow (ADR-0009).

    Not a tenant table: the App belongs to the installation. ``workspace_id`` only says whose
    Admin started it (the owner of the job and the audit entries). ``state_hash`` is the
    SHA-256 of the single-use ``state``, bound to ``session_id``; ``code`` is GitHub's one-hour
    manifest code, kept only while ``converting`` and cleared on every outcome. Neither is ever
    returned by the API.
    """

    __tablename__ = "github_app_registrations"
    __table_args__ = (
        check_in("status", GitHubAppRegistrationStatus),
        CheckConstraint("code IS NULL OR status = 'converting'", name="code_only_converting"),
        CheckConstraint(
            "state_hash IS NULL OR octet_length(state_hash) = 32", name="state_hash_length"
        ),
        Index(
            APP_REGISTRATION_CONVERTING,
            "status",
            unique=True,
            postgresql_where=text("status = 'converting'"),
        ),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sessions.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(20))
    state_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    state_expires_at: Mapped[Timestamp]
    code: Mapped[str | None] = mapped_column(String(128))
    failure_reason: Mapped[str | None] = mapped_column(String(50))
    app_slug: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[CreatedAt]


class GitHubReachability(StrEnum):
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"
    NOT_CONFIGURED = "not_configured"


class WorkerHeartbeat(Base):
    """One worker process's liveness and its last GitHub reachability check (SCRUM-131).

    Not a tenant table: no ``workspace_id``, the worker belongs to the installation. The row
    for ``worker_id`` (``<host>:<pid>``) is upserted every 15 s; ``github_reason`` is a code
    (``http_401``, ``timeout``, ``network``), never exception text. Old rows are pruned by the
    ``retention`` sweep.
    """

    __tablename__ = "worker_heartbeats"
    __table_args__ = (check_in("github_status", GitHubReachability),)

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    started_at: Mapped[Timestamp]
    last_seen_at: Mapped[Timestamp]
    github_status: Mapped[str | None] = mapped_column(String(20))
    github_reason: Mapped[str | None] = mapped_column(String(50))
    github_checked_at: Mapped[Timestamp | None]


class WebhookDelivery(Base):
    """One received GitHub delivery. The primary key de-duplicates ``X-GitHub-Delivery``.

    Not a tenant table: deliveries are recorded before they are matched to a workspace.
    """

    __tablename__ = "webhook_deliveries"

    delivery_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event: Mapped[str] = mapped_column(String(50))
    received_at: Mapped[CreatedAt]
    processed_at: Mapped[Timestamp | None]
    outcome: Mapped[str | None] = mapped_column(String(50))
