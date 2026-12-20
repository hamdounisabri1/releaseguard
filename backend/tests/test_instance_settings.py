"""Encrypted instance settings (ADR-0009, SCRUM-128)."""

import base64
from contextlib import nullcontext
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import SecretBox, SecretsKeyError, key_id
from app.models.integrations import InstanceSetting, InstanceSettingName
from app.repositories import instance_settings as repo
from app.services import instance_settings_service as service
from tests.conftest import build_app

KEY_A = base64.b64encode(b"A" * 32).decode()
KEY_B = base64.b64encode(b"B" * 32).decode()
KEY_C = base64.b64encode(b"C" * 32).decode()
PLAINTEXT = "whsec_plaintext-value-1234"


def make_settings(**values: Any) -> Settings:
    return Settings(_env_file=None, env="local", site_origin="http://localhost:3000", **values)


def _rows(db: Session) -> dict[str, InstanceSetting]:
    return {row.name: row for row in repo.list_all(db)}


def test_values_round_trip_and_are_stored_as_ciphertext(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(
        db,
        settings,
        {
            InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT,
            InstanceSettingName.GITHUB_APP_SLUG: "release-guard",
        },
    )
    assert service.read_all(db, settings) == {
        InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT,
        InstanceSettingName.GITHUB_APP_SLUG: "release-guard",
    }
    row = _rows(db)["github_webhook_secret"]
    assert PLAINTEXT.encode() not in bytes(row.ciphertext)
    assert row.key_id == key_id(b"A" * 32)
    assert len(bytes(row.nonce)) == 12


def test_a_write_uses_a_fresh_nonce_and_replaces_the_value(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    name = InstanceSettingName.AI_API_KEY
    service.put(db, settings, {name: "one"})
    first = _rows(db)["ai_api_key"]
    first_nonce, first_ciphertext = bytes(first.nonce), bytes(first.ciphertext)
    service.put(db, settings, {name: "one"})
    second = _rows(db)["ai_api_key"]
    assert bytes(second.nonce) != first_nonce
    assert bytes(second.ciphertext) != first_ciphertext
    service.put(db, settings, {name: "two"})
    assert service.read_all(db, settings) == {name: "two"}


def test_a_ciphertext_copied_under_another_name_does_not_decrypt() -> None:
    box = SecretBox(b"A" * 32)
    sealed = box.encrypt("github_app_slug", "release-guard")
    assert box.decrypt("github_app_slug", sealed) == "release-guard"
    with pytest.raises(SecretsKeyError):
        box.decrypt("ai_api_key", sealed)


def test_a_tampered_ciphertext_does_not_decrypt(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, settings, {InstanceSettingName.AI_API_KEY: "sk-fixture"})
    row = _rows(db)["ai_api_key"]
    flipped = bytearray(bytes(row.ciphertext))
    flipped[0] ^= 1
    db.execute(
        text("UPDATE instance_settings SET ciphertext = :c WHERE name = 'ai_api_key'"),
        {"c": bytes(flipped)},
    )
    with pytest.raises(SecretsKeyError) as error:
        service.check_key(db, settings)
    assert error.value.reason == "wrong"


def test_no_rows_start_fine_with_or_without_a_key(db: Session) -> None:
    assert service.check_key(db, make_settings()) == 0
    assert service.check_key(db, make_settings(secrets_encryption_key=KEY_A)) == 0
    assert service.rotate(db, make_settings()) == 0


def test_stored_values_without_a_key_stop_startup_and_print_no_value(db: Session) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {
            InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT,
            InstanceSettingName.AI_API_KEY: "sk-fixture-value",
        },
    )
    with pytest.raises(SecretsKeyError) as error:
        service.check_key(db, make_settings())
    message = str(error.value)
    assert error.value.reason == "missing"
    assert message == (
        "2 instance settings are stored encrypted but SECRETS_ENCRYPTION_KEY is not set"
    )
    assert PLAINTEXT not in message
    assert "sk-fixture-value" not in message
    assert error.value.__cause__ is None


def test_a_wrong_key_stops_startup_and_prints_no_value_or_key(db: Session) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT},
    )
    with pytest.raises(SecretsKeyError) as error:
        service.check_key(db, make_settings(secrets_encryption_key=KEY_B))
    assert error.value.reason == "wrong"
    assert str(error.value) == (
        "1 instance settings can't be decrypted with "
        "SECRETS_ENCRYPTION_KEY or SECRETS_ENCRYPTION_KEY_PREVIOUS"
    )
    for secret in (PLAINTEXT, KEY_A, KEY_B):
        assert secret not in str(error.value)
        assert secret not in repr(error.value)
    # Reading is refused the same way.
    with pytest.raises(SecretsKeyError):
        service.read_all(db, make_settings(secrets_encryption_key=KEY_B))


def test_put_without_a_key_refuses_and_writes_nothing(db: Session) -> None:
    with pytest.raises(SecretsKeyError) as error:
        service.put(db, make_settings(), {InstanceSettingName.AI_API_KEY: "sk-fixture-value"})
    assert error.value.reason == "missing"
    assert repo.list_all(db) == []


def test_rows_under_the_previous_key_are_read_then_rotated_once(db: Session) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {
            InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT,
            InstanceSettingName.AI_API_KEY: "sk-fixture-value",
        },
    )
    rotating = make_settings(secrets_encryption_key=KEY_B, secrets_encryption_key_previous=KEY_A)
    assert service.check_key(db, rotating) == 2
    assert service.read_all(db, rotating)[InstanceSettingName.AI_API_KEY] == "sk-fixture-value"

    assert service.rotate(db, rotating) == 2
    assert {row.key_id for row in _rows(db).values()} == {key_id(b"B" * 32)}
    assert service.rotate(db, rotating) == 0
    # Now the current key alone reads everything, and the old one no longer does.
    after = make_settings(secrets_encryption_key=KEY_B)
    assert service.read_all(db, after)[InstanceSettingName.GITHUB_WEBHOOK_SECRET] == PLAINTEXT
    with pytest.raises(SecretsKeyError):
        service.check_key(db, make_settings(secrets_encryption_key=KEY_A))


def test_a_row_under_an_unknown_key_blocks_rotation_and_changes_nothing(db: Session) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {InstanceSettingName.AI_API_KEY: "sk-fixture-value"},
    )
    before = bytes(_rows(db)["ai_api_key"].ciphertext)
    with pytest.raises(SecretsKeyError):
        service.rotate(
            db, make_settings(secrets_encryption_key=KEY_C, secrets_encryption_key_previous=KEY_B)
        )
    assert bytes(_rows(db)["ai_api_key"].ciphertext) == before


def test_an_unknown_setting_name_is_refused_by_the_database(db: Session) -> None:
    with pytest.raises(Exception, match="ck_instance_settings_name"), db.begin_nested():
        db.execute(
            text(
                "INSERT INTO instance_settings (name, key_id, nonce, ciphertext) "
                "VALUES ('anything', 'x', :n, :c)"
            ),
            {"n": b"0" * 12, "c": b"x"},
        )


def test_a_nonce_of_the_wrong_length_is_refused_by_the_database(db: Session) -> None:
    with pytest.raises(Exception, match="ck_instance_settings_nonce_length"), db.begin_nested():
        db.execute(
            text(
                "INSERT INTO instance_settings (name, key_id, nonce, ciphertext) "
                "VALUES ('ai_api_key', 'x', :n, :c)"
            ),
            {"n": b"short", "c": b"x"},
        )


def test_the_environment_wins_over_the_store_and_the_store_fills_the_rest(db: Session) -> None:
    base = make_settings(
        secrets_encryption_key=KEY_A,
        github_app_id=99,
        github_app_slug="from-env",
        github_webhook_secret=SecretStr("env-webhook"),
    )
    service.put(
        db,
        base,
        {
            InstanceSettingName.GITHUB_APP_SLUG: "from-store",
            InstanceSettingName.GITHUB_WEBHOOK_SECRET: "store-webhook",
            InstanceSettingName.GITHUB_APP_ID: "4242",
            InstanceSettingName.GITHUB_APP_CLIENT_ID: "Iv1.fixture",
            InstanceSettingName.GITHUB_APP_CLIENT_SECRET: "store-client-secret",
            InstanceSettingName.AI_API_KEY: "sk-store",
        },
    )
    effective = service.effective_settings(db, base)
    assert effective.github_app_id == 99
    assert effective.github_app_slug == "from-env"
    assert effective.github_webhook_secret is not None
    assert effective.github_webhook_secret.get_secret_value() == "env-webhook"
    assert effective.github_app_client_id == "Iv1.fixture"
    assert effective.github_app_client_secret is not None
    assert effective.github_app_client_secret.get_secret_value() == "store-client-secret"
    assert effective.ai_api_key is not None
    assert effective.ai_api_key.get_secret_value() == "sk-store"
    assert effective.ai_enabled
    # The original object is untouched, and secrets stay out of its repr.
    assert base.github_app_client_secret is None
    assert "store-client-secret" not in repr(effective)


def test_a_stored_app_takes_every_app_field_from_the_store(db: Session) -> None:
    # Leftovers of another App in the env (no GITHUB_APP_ID) never mix with the stored App.
    base = make_settings(
        secrets_encryption_key=KEY_A,
        github_app_private_key_path="/old/app.pem",
        github_app_slug="old-app",
        github_app_client_id="Iv1.old",
        github_app_client_secret=SecretStr("old-client-secret"),
        github_webhook_secret=SecretStr("old-webhook"),
        ai_api_key=SecretStr("sk-env"),
    )
    service.put(
        db,
        base,
        {
            InstanceSettingName.GITHUB_APP_ID: "4242",
            InstanceSettingName.GITHUB_APP_PRIVATE_KEY: "stored-pem",
            InstanceSettingName.GITHUB_APP_SLUG: "new-app",
            InstanceSettingName.GITHUB_APP_CLIENT_ID: "Iv1.new",
            InstanceSettingName.GITHUB_APP_CLIENT_SECRET: "new-client-secret",
        },
    )
    effective = service.effective_settings(db, base)
    assert effective.github_app_id == 4242
    assert effective.github_app_private_key_path is None
    assert effective.github_app_private_key is not None
    assert effective.github_app_private_key.get_secret_value() == "stored-pem"
    assert effective.github_app_slug == "new-app"
    assert effective.github_app_client_id == "Iv1.new"
    assert effective.github_app_client_secret is not None
    assert effective.github_app_client_secret.get_secret_value() == "new-client-secret"
    # The stored App has no webhook secret: the old one is dropped, not reused.
    assert effective.github_webhook_secret is None
    # Settings outside the App keep the env-first rule.
    assert effective.ai_api_key is not None
    assert effective.ai_api_key.get_secret_value() == "sk-env"


def test_the_stored_private_key_fills_in_only_when_no_key_or_path_is_set(db: Session) -> None:
    base = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, base, {InstanceSettingName.GITHUB_APP_PRIVATE_KEY: "stored-pem"})
    filled = service.effective_settings(db, base)
    assert filled.github_app_private_key is not None
    assert filled.github_app_private_key.get_secret_value() == "stored-pem"
    assert "stored-pem" not in repr(filled)
    with_env = make_settings(
        secrets_encryption_key=KEY_A, github_app_private_key=SecretStr("env-pem")
    )
    kept = service.effective_settings(db, with_env)
    assert kept.github_app_private_key is not None
    assert kept.github_app_private_key.get_secret_value() == "env-pem"
    with_path = make_settings(
        secrets_encryption_key=KEY_A, github_app_private_key_path="/k/app.pem"
    )
    assert service.effective_settings(db, with_path).github_app_private_key is None


def test_the_fingerprint_changes_when_a_setting_is_stored(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    empty = service.fingerprint(db)
    service.put(db, settings, {InstanceSettingName.GITHUB_APP_SLUG: "one"})
    one = service.fingerprint(db)
    assert one != empty
    # (The test's transaction has one clock reading, so a second row stands in for a later edit.)
    service.put(db, settings, {InstanceSettingName.GITHUB_APP_ID: "7"})
    assert service.fingerprint(db) != one


def test_a_malformed_stored_app_id_fails_without_echoing_it(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, settings, {InstanceSettingName.GITHUB_APP_ID: "app-id-secretish-77"})
    with pytest.raises(service.InvalidStoredSettingError) as error:
        service.effective_settings(db, settings)
    assert "app-id-secretish-77" not in str(error.value)
    assert error.value.__context__ is None or error.value.__suppress_context__


def test_a_stored_app_id_of_zero_is_refused(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, settings, {InstanceSettingName.GITHUB_APP_ID: "0"})
    with pytest.raises(service.InvalidStoredSettingError):
        service.effective_settings(db, settings)


def test_a_stored_secret_keeps_its_surrounding_spaces(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, settings, {InstanceSettingName.AI_API_KEY: " sk-padded "})
    ai_key = service.effective_settings(db, settings).ai_api_key
    assert ai_key is not None and ai_key.get_secret_value() == " sk-padded "


def test_a_blank_stored_value_counts_as_unset(db: Session) -> None:
    settings = make_settings(secrets_encryption_key=KEY_A)
    service.put(db, settings, {InstanceSettingName.AI_API_KEY: "   "})
    assert service.effective_settings(db, settings).ai_api_key is None


def test_effective_settings_without_rows_is_the_same_object(db: Session) -> None:
    settings = make_settings()
    assert service.effective_settings(db, settings) is settings


async def test_the_api_refuses_to_start_when_the_stored_values_cannot_be_read(
    db: Session,
) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {InstanceSettingName.GITHUB_WEBHOOK_SECRET: PLAINTEXT},
    )
    app = build_app(secrets_encryption_key=KEY_B)
    app.state.session_factory = lambda: nullcontext(db)
    with pytest.raises(SecretsKeyError) as error:
        async with app.router.lifespan_context(app):
            pass
    assert PLAINTEXT not in str(error.value)

    app = build_app()
    app.state.session_factory = lambda: nullcontext(db)
    with pytest.raises(SecretsKeyError):
        async with app.router.lifespan_context(app):
            pass


async def test_the_api_rotates_on_startup_and_starts_without_a_database(db: Session) -> None:
    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {InstanceSettingName.AI_API_KEY: "sk-fixture-value"},
    )
    app = build_app(secrets_encryption_key=KEY_B, secrets_encryption_key_previous=KEY_A)
    app.state.session_factory = lambda: nullcontext(db)
    async with app.router.lifespan_context(app):
        pass
    assert {row.key_id for row in _rows(db).values()} == {key_id(b"B" * 32)}

    def unreachable() -> Any:
        raise OperationalError("connect", {}, Exception("connection refused"))

    down = build_app(secrets_encryption_key=KEY_B)
    down.state.session_factory = unreachable
    async with down.router.lifespan_context(down):  # warns, doesn't stop: /readyz reports it
        pass


class _PgError(Exception):
    """Stands in for a psycopg error: the driver class and SQLSTATE the lifespan may log."""

    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


async def test_the_api_starts_on_an_unmigrated_database() -> None:
    def unmigrated() -> Any:
        raise ProgrammingError("select", {}, _PgError("42P01", 'relation "x" does not exist'))

    app = build_app(secrets_encryption_key=KEY_B)
    app.state.session_factory = unmigrated
    async with app.router.lifespan_context(app):  # warns, doesn't stop: /readyz reports it
        pass


async def test_another_database_error_stops_startup_without_its_message() -> None:
    detail = "DETAIL: Key (token_hash)=(\\x5ec7e7) already exists."

    def broken() -> Any:
        raise ProgrammingError("insert", {}, _PgError("42501", detail))

    app = build_app(secrets_encryption_key=KEY_B)
    app.state.session_factory = broken
    with pytest.raises(RuntimeError) as error:
        async with app.router.lifespan_context(app):
            pass
    assert "5ec7e7" not in str(error.value)
    assert error.value.__suppress_context__


def test_the_worker_check_runs_before_the_loop(db: Session) -> None:
    from app.worker.__main__ import _check_instance_settings

    service.put(
        db,
        make_settings(secrets_encryption_key=KEY_A),
        {InstanceSettingName.AI_API_KEY: "sk-fixture-value"},
    )
    with pytest.raises(SecretsKeyError):
        _check_instance_settings(lambda: nullcontext(db), make_settings())  # type: ignore[arg-type]
    _check_instance_settings(lambda: nullcontext(db), make_settings(secrets_encryption_key=KEY_A))  # type: ignore[arg-type]


def test_the_table_holds_no_plaintext_column(db: Session) -> None:
    columns = {
        row[0]
        for row in db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'instance_settings'"
            )
        )
    }
    assert columns == {"name", "key_id", "nonce", "ciphertext", "updated_at"}
    assert db.scalars(select(InstanceSetting)).all() == []
