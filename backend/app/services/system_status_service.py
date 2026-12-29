"""``GET /system/status`` (SCRUM-144): what the worker and the database say about the
installation, for an Admin. Reads stored facts only: the API never calls GitHub (ADR-0001), and
nothing returned is a value, a URL or a credential.
"""

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.permissions import Capability
from app.models.integrations import GitHubReachability
from app.repositories import system_status as status_repository
from app.schemas.system import (
    AIStatusOut,
    GitHubAppStatusItemOut,
    MigrationsStatusOut,
    Reachability,
    SystemStatusOut,
    WebhooksStatusOut,
    WorkerStatusOut,
)
from app.services.auth_service import Principal
from app.services.authz import ensure_can
from app.services.github_app_manifest_service import app_source

# Three missed beats (the worker writes one every 15 s).
WORKER_DOWN_AFTER = timedelta(seconds=60)
START_COMMAND = "docker compose -f infra/docker-compose.yml up -d worker"
PRODUCTION_START_COMMAND = (
    "docker compose --env-file .env -f infra/docker-compose.prod.yml up -d worker"
)
DEV_START_COMMAND = "cd backend && uv run python -m app.worker"
_REACHABILITY: dict[str, Reachability] = {
    GitHubReachability.REACHABLE.value: "reachable",
    GitHubReachability.UNREACHABLE.value: "unreachable",
    GitHubReachability.NOT_CONFIGURED.value: "not_configured",
}
_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


@lru_cache(maxsize=1)
def migration_head() -> str | None:
    """The newest revision shipped with this build (read from the migration scripts once)."""
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return ScriptDirectory.from_config(config).get_current_head()


def system_status(
    db: Session,
    principal: Principal,
    env_settings: Settings,
    now: datetime,
) -> SystemStatusOut:
    """Admin only. ``env_settings`` tells where the App comes from and whether AI is on: the
    AI jobs are queued from the env settings, so a key only in the store doesn't turn them on."""
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    beat = status_repository.latest_heartbeat(db)
    up = beat is not None and now - beat.last_seen_at <= WORKER_DOWN_AFTER
    current = status_repository.current_revision(db)
    head = migration_head()
    source = app_source(db, env_settings)
    production = env_settings.env == "production"
    return SystemStatusOut(
        worker=WorkerStatusOut(
            status="up" if up else "down",
            last_seen_at=beat.last_seen_at if beat else None,
            start_command=PRODUCTION_START_COMMAND if production else START_COMMAND,
            dev_start_command=None if production else DEV_START_COMMAND,
        ),
        migrations=MigrationsStatusOut(
            at_head=current is not None and current == head, current=current, head=head
        ),
        github_app=GitHubAppStatusItemOut(
            configured=source is not None,
            source=source,
            reachability=_reachability(beat.github_status if beat else None),
            checked_at=beat.github_checked_at if beat else None,
        ),
        webhooks=WebhooksStatusOut(last_delivery_at=status_repository.last_delivery_at(db)),
        ai=AIStatusOut(enabled=env_settings.ai_enabled),
    )


def _reachability(stored: str | None) -> Reachability:
    """The worker's stored code (a CHECK keeps it to the enum), or ``unknown``."""
    return _REACHABILITY.get(stored or "", "unknown")
