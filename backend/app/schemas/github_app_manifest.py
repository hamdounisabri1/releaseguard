"""Request and response bodies for the GitHub App manifest flow (``/integrations/github/app``)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.integrations import GitHubAppRegistrationStatus


class ManifestStart(BaseModel):
    """Optional owner of the new App: a GitHub organization (default: the Admin's account)."""

    model_config = ConfigDict(extra="forbid")

    organization: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$",
        description="A GitHub organization login that should own the App.",
    )


class ManifestStartOut(BaseModel):
    manifest: dict[str, Any] = Field(
        description="The App manifest. The page posts it as the `manifest` form field to "
        "`post_url`."
    )
    state: str = Field(
        description="Single use, bound to this session, valid 10 minutes; the page appends it "
        "to `post_url` as `?state=` and GitHub returns it to the redirect URL."
    )
    post_url: str = Field(description="Where the page submits the manifest form on GitHub.")
    expires_at: datetime = Field(description="When the state stops being accepted.")


class ManifestCallback(BaseModel):
    """What GitHub's redirect after the manifest carries (``?code=…&state=…``)."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(
        pattern=r"^[A-Za-z0-9_-]{1,128}$", description="GitHub's one-hour manifest code."
    )
    state: str = Field(
        pattern=r"^[A-Za-z0-9_-]{16,128}$",
        description="The state this session got from `POST /integrations/github/app/manifest`.",
    )


class RegistrationOut(BaseModel):
    status: GitHubAppRegistrationStatus
    failure_reason: str | None = Field(description="A reason code when `failed`.")
    app_slug: str | None = Field(description="The new App's slug once `succeeded`.")
    updated_at: datetime


class GitHubAppStatusOut(BaseModel):
    available: bool = Field(
        description="True when the manifest flow may start: no App is configured yet and "
        "`SECRETS_ENCRYPTION_KEY` is set."
    )
    source: Literal["env", "store"] | None = Field(
        description="Where the configured App's credentials come from, if any."
    )
    registration: RegistrationOut | None = Field(description="The latest manifest run, if any.")
