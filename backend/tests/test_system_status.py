"""``GET /system/status`` (SCRUM-144): Admin only, and read from what the worker and the database
recorded. It never calls GitHub and never returns a value, a URL or a credential.
"""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import WorkerHeartbeat
from app.models.integrations import InstanceSettingName, WebhookDelivery
from app.services import instance_settings_service
from app.services.system_status_service import DEV_START_COMMAND, START_COMMAND, migration_head
from tests.conftest import sign_in
from tests.factories import make_workspace, make_workspace_user

URL = "/api/v1/system/status"
KEY = base64.b64encode(b"K" * 32).decode()
SECRET = "super-secret-value-123"  # noqa: S105 (a fake credential that must never be echoed)


def _env(db_app: FastAPI, **update: Any) -> None:
    db_app.state.env_settings = db_app.state.env_settings.model_copy(update=update)
    db_app.state.settings = db_app.state.env_settings


@pytest.fixture(autouse=True)
def _no_app(db_app: FastAPI) -> None:
    _env(db_app, github_app_id=None, ai_api_key=None, secrets_encryption_key=SecretStr(KEY))


def _as(client: AsyncClient, db: Session, role: Role = Role.ADMIN) -> None:
    workspace = make_workspace(db)
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)


def _beat(db: Session, age_seconds: float, **fields: Any) -> WorkerHeartbeat:
    now = datetime.now(UTC)
    row = WorkerHeartbeat(
        worker_id="host:1:1",
        started_at=now - timedelta(hours=1),
        last_seen_at=now - timedelta(seconds=age_seconds),
        **fields,
    )
    db.add(row)
    db.flush()
    return row


async def _get(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


async def test_admin_gets_every_item(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)

    data = await _get(db_client)

    assert set(data) == {"worker", "migrations", "github_app", "webhooks", "ai"}
    assert set(data["worker"]) == {
        "status",
        "last_seen_at",
        "start_command",
        "dev_start_command",
    }
    assert set(data["migrations"]) == {"at_head", "current", "head"}
    assert set(data["github_app"]) == {"configured", "source", "reachability", "checked_at"}
    assert set(data["webhooks"]) == {"last_delivery_at"}
    assert set(data["ai"]) == {"enabled"}


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_other_roles_are_refused(db_client: AsyncClient, db: Session, role: Role) -> None:
    _as(db_client, db, role)

    response = await db_client.get(URL)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


async def test_unauthenticated_is_401(db_client: AsyncClient) -> None:
    response = await db_client.get(URL)

    assert response.status_code == 401


async def test_no_heartbeat_shows_the_worker_down_with_the_start_command(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)

    worker = (await _get(db_client))["worker"]

    assert worker["status"] == "down"
    assert worker["last_seen_at"] is None
    assert worker["start_command"] == START_COMMAND
    assert worker["dev_start_command"] == DEV_START_COMMAND


async def test_production_shows_the_production_start_command_and_no_source_hint(
    db_app: FastAPI, db_client: AsyncClient, db: Session
) -> None:
    _env(db_app, env="production")
    _as(db_client, db)

    worker = (await _get(db_client))["worker"]

    assert worker["start_command"] == (
        "docker compose --env-file .env -f infra/docker-compose.prod.yml up -d worker"
    )
    assert worker["dev_start_command"] is None


async def test_local_shows_the_development_start_commands(
    db_app: FastAPI, db_client: AsyncClient, db: Session
) -> None:
    _env(db_app, env="local")
    _as(db_client, db)

    worker = (await _get(db_client))["worker"]

    assert worker["start_command"] == "docker compose -f infra/docker-compose.yml up -d worker"
    assert worker["dev_start_command"] == DEV_START_COMMAND


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_other_roles_are_refused_in_production(
    db_app: FastAPI, db_client: AsyncClient, db: Session, role: Role
) -> None:
    _env(db_app, env="production")
    _as(db_client, db, role)

    response = await db_client.get(URL)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


async def test_a_61_second_old_heartbeat_is_down(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    _beat(db, 61)

    worker = (await _get(db_client))["worker"]

    assert worker["status"] == "down"
    assert worker["last_seen_at"] is not None
    assert worker["start_command"] == START_COMMAND


async def test_a_fresh_heartbeat_is_up(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    _beat(db, 5)

    assert (await _get(db_client))["worker"]["status"] == "up"


async def test_the_newest_of_several_workers_decides(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    _beat(db, 600)
    now = datetime.now(UTC)
    db.add(WorkerHeartbeat(worker_id="host:2:2", started_at=now, last_seen_at=now))
    db.flush()

    assert (await _get(db_client))["worker"]["status"] == "up"


async def test_migrations_are_at_head_on_the_test_database(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)

    migrations = (await _get(db_client))["migrations"]

    assert migrations["at_head"] is True
    assert migrations["current"] == migrations["head"] == migration_head()
    assert migrations["head"]


async def test_the_app_source_is_none_env_or_store(
    db_client: AsyncClient, db_app: FastAPI, db: Session
) -> None:
    _as(db_client, db)

    assert (await _get(db_client))["github_app"] == {
        "configured": False,
        "source": None,
        "reachability": "unknown",
        "checked_at": None,
    }

    instance_settings_service.put(
        db, db_app.state.env_settings, {InstanceSettingName.GITHUB_APP_ID: "42"}
    )
    github_app = (await _get(db_client))["github_app"]
    assert (github_app["configured"], github_app["source"]) == (True, "store")

    _env(db_app, github_app_id=7)
    github_app = (await _get(db_client))["github_app"]
    assert (github_app["configured"], github_app["source"]) == (True, "env")


async def test_reachability_is_copied_from_the_heartbeat(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)
    checked = datetime.now(UTC) - timedelta(minutes=2)
    _beat(
        db,
        5,
        github_status="unreachable",
        github_reason="http_401",
        github_checked_at=checked,
    )

    github_app = (await _get(db_client))["github_app"]

    assert github_app["reachability"] == "unreachable"
    assert datetime.fromisoformat(github_app["checked_at"]) == checked
    assert "http_401" not in json.dumps(github_app)


async def test_a_heartbeat_that_has_not_checked_yet_is_unknown(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db)
    _beat(db, 5)

    assert (await _get(db_client))["github_app"]["reachability"] == "unknown"


async def test_last_delivery_is_null_then_the_newest(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db)
    assert (await _get(db_client))["webhooks"]["last_delivery_at"] is None

    older = datetime.now(UTC) - timedelta(hours=2)
    newer = datetime.now(UTC) - timedelta(minutes=3)
    db.add(WebhookDelivery(delivery_id="d-1", event="workflow_run", received_at=older))
    db.add(WebhookDelivery(delivery_id="d-2", event="workflow_run", received_at=newer))
    db.flush()

    got = (await _get(db_client))["webhooks"]["last_delivery_at"]
    assert datetime.fromisoformat(got) == newer


async def test_ai_is_off_without_a_key_and_on_with_one(
    db_client: AsyncClient, db_app: FastAPI, db: Session
) -> None:
    _as(db_client, db)
    assert (await _get(db_client))["ai"] == {"enabled": False}

    _env(db_app, ai_api_key=SecretStr("   "))
    assert (await _get(db_client))["ai"] == {"enabled": False}

    _env(db_app, ai_api_key=SecretStr("sk-ant-fixture"))
    assert (await _get(db_client))["ai"] == {"enabled": True}


async def test_the_body_never_carries_a_secret_value(
    db_client: AsyncClient, db_app: FastAPI, db: Session
) -> None:
    _as(db_client, db)
    instance_settings_service.put(
        db,
        db_app.state.env_settings,
        {
            InstanceSettingName.GITHUB_APP_ID: "42",
            InstanceSettingName.GITHUB_APP_CLIENT_SECRET: SECRET,
            InstanceSettingName.GITHUB_APP_PRIVATE_KEY: SECRET,
            InstanceSettingName.GITHUB_WEBHOOK_SECRET: SECRET,
        },
    )
    _env(db_app, ai_api_key=SecretStr(SECRET), github_webhook_secret=SecretStr(SECRET))
    _beat(db, 5, github_status="reachable", github_checked_at=datetime.now(UTC))

    response = await db_client.get(URL)

    assert response.status_code == 200
    assert SECRET not in response.text
    assert KEY not in response.text
    assert "http" not in response.text
