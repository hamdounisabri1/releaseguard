"""Request and response bodies for ``/integrations``."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import InstallationRepository
from app.models.enums import IntegrationProvider, IntegrationStatus

# GitHub ids are positive 64-bit integers.
_MAX_BIGINT = 2**63 - 1


class GitHubInstallCallback(BaseModel):
    """What GitHub's redirect after an install carries (``?code=…&installation_id=…&
    setup_action=…&state=…``, with "Request user authorization (OAuth) during installation" on);
    the frontend posts it here with the Admin's session. ``state`` must be the one this session
    got from ``POST /integrations/github/install-state``; the worker exchanges ``code`` to check
    that the Admin can access the installation.
    """

    model_config = ConfigDict(extra="forbid")

    installation_id: int = Field(gt=0, le=_MAX_BIGINT)
    setup_action: Literal["install", "update"] = "install"
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,255}$", description="GitHub's OAuth code.")
    state: str = Field(
        pattern=r"^[A-Za-z0-9_-]{16,128}$",
        description="The install state this session started (single use, 10 minutes).",
    )


class IntegrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: IntegrationProvider
    installation_id: int
    status: IntegrationStatus = Field(
        description="`pending` until the worker confirms the installation with GitHub; "
        "`active` once it does (only then are dispatches allowed); `invalid` when GitHub "
        "couldn't confirm the Admin who connected it can access it (or doesn't know it); "
        "`disconnected` after an Admin removes it."
    )
    account_login: str | None = Field(description="The GitHub account the App is installed on.")
    permissions_summary: dict[str, Any]
    created_at: datetime
    connected_at: datetime | None
    disconnected_at: datetime | None


class GitHubInstallUrlOut(BaseModel):
    url: str | None = Field(
        description="Where an Admin installs the GitHub App (`GITHUB_APP_SLUG`); null when "
        "the slug isn't configured."
    )


class GitHubInstallStartOut(BaseModel):
    url: str = Field(
        description="The App's install page with a fresh `state` bound to this session; open it "
        "and GitHub sends the Admin back to Settings → GitHub with that `state`."
    )
    expires_at: datetime = Field(description="When the state stops being accepted.")


class InstallationRepositoryOut(BaseModel):
    """One repository the installation can access, as the worker last listed it."""

    github_repository_id: int
    full_name: str = Field(description="`owner/name`.")
    owner: str
    name: str
    default_branch: str
    private: bool
    archived: bool
    application_id: uuid.UUID | None = Field(
        description="The active application in this workspace already bound to the repository "
        "(its `repository_id` is this repository's id), or null."
    )
    synced_at: datetime = Field(description="When the worker last confirmed it with GitHub.")

    @classmethod
    def from_row(
        cls, row: InstallationRepository, application_id: uuid.UUID | None
    ) -> "InstallationRepositoryOut":
        return cls(
            github_repository_id=row.github_repository_id,
            full_name=f"{row.owner}/{row.name}",
            owner=row.owner,
            name=row.name,
            default_branch=row.default_branch,
            private=row.private,
            archived=row.archived,
            application_id=application_id,
            synced_at=row.synced_at,
        )


class RepositoryRefreshOut(BaseModel):
    queued: bool = Field(
        description="True when a sync job was queued; false when one is already waiting."
    )
