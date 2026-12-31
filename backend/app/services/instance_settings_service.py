"""Encrypted instance settings (ADR-0009, SCRUM-128).

The GitHub App's credentials and the AI key may live in ``instance_settings``, sealed with
``SECRETS_ENCRYPTION_KEY``, instead of the environment. An environment variable always wins over
a stored value. Nothing here logs, returns in an error or otherwise exposes a value or a key.

Transactions: ``check_key`` and ``read_all`` only read; ``put`` never commits (the caller's
transaction); ``rotate`` commits its own work, since it runs at startup.
"""

from datetime import datetime

from pydantic import SecretStr
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import Sealed, SecretBox, SecretsKeyError
from app.core.logging import get_logger
from app.models.integrations import InstanceSetting, InstanceSettingName
from app.repositories import instance_settings as repo
from app.services.github_client import AppCredentials

logger = get_logger(__name__)


class InvalidStoredSettingError(ValueError):
    """A decrypted value that doesn't fit its setting. Names the setting, never the value."""

    def __init__(self, name: InstanceSettingName) -> None:
        super().__init__(f"the stored instance setting {name.value} is not valid")
        self.name = name


def _box(settings: Settings) -> SecretBox:
    current, previous = settings.secrets_encryption_keys
    return SecretBox(current, previous)


def _sealed(row: InstanceSetting) -> Sealed:
    return Sealed(row.key_id, bytes(row.nonce), bytes(row.ciphertext))


def _decrypt_all(
    box: SecretBox, rows: list[InstanceSetting] | tuple[InstanceSetting, ...]
) -> dict[str, str]:
    """Decrypt every row, or raise one ``SecretsKeyError`` counting the rows that failed."""
    if rows and not box.can_encrypt:
        raise SecretsKeyError("missing", len(rows))
    values: dict[str, str] = {}
    failed = 0
    for row in rows:
        try:
            values[row.name] = box.decrypt(row.name, _sealed(row))
        except SecretsKeyError:
            failed += 1
    if failed:
        raise SecretsKeyError("wrong", failed)
    return values


def check_key(db: Session, settings: Settings) -> int:
    """Startup check: the configured key(s) must read every stored row. Returns the row count.

    No rows: always fine (nothing is encrypted yet, so a missing key is allowed).
    """
    rows = repo.list_all(db)
    _decrypt_all(_box(settings), list(rows))
    return len(rows)


def rotate(db: Session, settings: Settings) -> int:
    """Re-encrypt the rows still under another configured key (PREVIOUS) with the current one.

    Returns how many rows moved; a second call returns 0. Locks the rows, so two API processes
    starting together don't interleave. Commits.
    """
    box = _box(settings)
    if not box.can_encrypt:
        return 0
    rows = list(repo.list_for_update(db))
    moved = 0
    values = _decrypt_all(box, rows)
    for row in rows:
        if row.key_id == box.current_key_id:
            continue
        sealed = box.encrypt(row.name, values[row.name])
        repo.upsert(
            db,
            name=row.name,
            key_id=sealed.key_id,
            nonce=sealed.nonce,
            ciphertext=sealed.ciphertext,
        )
        moved += 1
    db.commit()
    if moved:
        logger.info("instance_settings.rotated", count=moved)
    return moved


def read_all(db: Session, settings: Settings) -> dict[InstanceSettingName, str]:
    """Every stored value, decrypted."""
    values = _decrypt_all(_box(settings), list(repo.list_all(db)))
    return {InstanceSettingName(name): value for name, value in values.items()}


def put(db: Session, settings: Settings, values: dict[InstanceSettingName, str]) -> None:
    """Encrypt and store ``values`` in the caller's transaction (never commits).

    Without ``SECRETS_ENCRYPTION_KEY`` nothing is written: ``SecretsKeyError('missing')``.
    """
    box = _box(settings)
    for name, value in values.items():
        sealed = box.encrypt(name.value, value)
        repo.upsert(
            db,
            name=name.value,
            key_id=sealed.key_id,
            nonce=sealed.nonce,
            ciphertext=sealed.ciphertext,
        )


def store_github_app(db: Session, settings: Settings, credentials: AppCredentials) -> None:
    """Store a manifest-made App's credentials (SCRUM-143), in the caller's transaction.

    Six values (five when GitHub sent no webhook secret: a localhost App has no webhook).
    Never commits; ``SecretsKeyError('missing')`` without ``SECRETS_ENCRYPTION_KEY``.
    """
    values = {
        InstanceSettingName.GITHUB_APP_ID: str(credentials.id),
        InstanceSettingName.GITHUB_APP_SLUG: credentials.slug,
        InstanceSettingName.GITHUB_APP_CLIENT_ID: credentials.client_id,
        InstanceSettingName.GITHUB_APP_CLIENT_SECRET: credentials.client_secret,
        InstanceSettingName.GITHUB_APP_PRIVATE_KEY: credentials.pem,
    }
    if credentials.webhook_secret is not None:
        values[InstanceSettingName.GITHUB_WEBHOOK_SECRET] = credentials.webhook_secret
    put(db, settings, values)


def fingerprint(db: Session) -> tuple[int, datetime | None]:
    """Cheap change marker of the stored settings (count, newest update); reads no value."""
    return repo.fingerprint(db)


# Every Settings field that belongs to one GitHub App (besides its id).
_GITHUB_APP_FIELDS = (
    "github_app_private_key_path",
    "github_app_private_key",
    "github_app_slug",
    "github_app_client_id",
    "github_app_client_secret",
    "github_webhook_secret",
)


def effective_settings(db: Session, settings: Settings) -> Settings:
    """``settings`` with the stored values filling what the environment leaves unset."""
    stored = read_all(db, settings)
    if not stored:
        return settings
    update: dict[str, object] = {}

    def fill(field: str, name: InstanceSettingName, convert: type | None = None) -> None:
        # model_copy skips the Settings validators, so apply their rules here: blank is unset
        # (like `_blank_is_unset`), and a bad value raises an error that names only the setting.
        # A secret is kept exactly as stored (only a blank one is skipped); the app id must be a
        # positive integer, like Settings' `ge=1`.
        value = stored.get(name, "")
        if getattr(settings, field) is not None or not value.strip():
            return
        if convert is SecretStr:
            update[field] = SecretStr(value)
        elif convert is int:
            digits = value.strip()
            if not digits.isascii() or not digits.isdigit() or int(digits) < 1:
                raise InvalidStoredSettingError(name) from None
            update[field] = int(digits)
        else:
            update[field] = value

    fill("github_app_id", InstanceSettingName.GITHUB_APP_ID, int)
    if "github_app_id" in update:
        # The App itself comes from the store (the manifest flow): all of its fields do, so a
        # leftover env key, slug, OAuth client or webhook secret of another App never mixes in.
        settings = settings.model_copy(update=dict.fromkeys(_GITHUB_APP_FIELDS))
    # The key is one setting with two spellings (a path or the PEM itself): stored text fills it
    # only when the environment gave neither.
    if settings.github_app_private_key_path is None:
        fill(
            "github_app_private_key",
            InstanceSettingName.GITHUB_APP_PRIVATE_KEY,
            SecretStr,
        )
    fill("github_app_slug", InstanceSettingName.GITHUB_APP_SLUG)
    fill("github_app_client_id", InstanceSettingName.GITHUB_APP_CLIENT_ID)
    fill("github_app_client_secret", InstanceSettingName.GITHUB_APP_CLIENT_SECRET, SecretStr)
    fill("github_webhook_secret", InstanceSettingName.GITHUB_WEBHOOK_SECRET, SecretStr)
    fill("ai_api_key", InstanceSettingName.AI_API_KEY, SecretStr)
    return settings.model_copy(update=update) if update else settings
