"""Response body of ``GET /system/status`` (SCRUM-144). Presence and codes only: never a value,
a URL or a credential.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Reachability = Literal["reachable", "unreachable", "not_configured", "unknown"]


class WorkerStatusOut(BaseModel):
    status: Literal["up", "down"] = Field(
        description="`down` when no worker ever reported or the last beat is over 60 s old."
    )
    last_seen_at: datetime | None = Field(description="The newest beat, null when none exists.")
    start_command: str = Field(
        description="How to start the worker with Docker Compose, on the running stack (`ENV`)."
    )
    dev_start_command: str | None = Field(
        description="How to start the worker from a source checkout; null in production."
    )


class MigrationsStatusOut(BaseModel):
    at_head: bool
    current: str | None = Field(description="The revision the database is at.")
    head: str | None = Field(description="The newest revision this build ships.")


class GitHubAppStatusItemOut(BaseModel):
    configured: bool
    source: Literal["env", "store"] | None = Field(
        description="Where the App's credentials come from; null when none is configured."
    )
    reachability: Reachability = Field(
        description="What the worker last recorded; `unknown` until it has checked."
    )
    checked_at: datetime | None = Field(description="When the worker last checked GitHub.")


class WebhooksStatusOut(BaseModel):
    last_delivery_at: datetime | None = Field(
        description="When the newest signed GitHub delivery arrived."
    )


class AIStatusOut(BaseModel):
    enabled: bool


class SystemStatusOut(BaseModel):
    worker: WorkerStatusOut
    migrations: MigrationsStatusOut
    github_app: GitHubAppStatusItemOut
    webhooks: WebhooksStatusOut
    ai: AIStatusOut
