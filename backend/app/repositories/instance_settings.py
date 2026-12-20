"""Data access for ``instance_settings`` (ADR-0009).

Unscoped on purpose: the table belongs to the installation, not a workspace (see
``UNSCOPED_REPOSITORIES`` in ``tests/test_scoping.py``). Never commits.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.integrations import InstanceSetting


def list_all(db: Session) -> Sequence[InstanceSetting]:
    # populate_existing: an upsert changes the row behind the identity map's back.
    return db.scalars(
        select(InstanceSetting)
        .order_by(InstanceSetting.name)
        .execution_options(populate_existing=True)
    ).all()


def fingerprint(db: Session) -> tuple[int, datetime | None]:
    """(row count, newest ``updated_at``): changes whenever a row is added or rewritten, so a
    process can tell cheaply that the stored settings moved (no value is read or decrypted).
    """
    row = db.execute(select(func.count(InstanceSetting.name), func.max(InstanceSetting.updated_at)))
    count, newest = row.one()
    return int(count), newest


def list_for_update(db: Session) -> Sequence[InstanceSetting]:
    """Every row, locked, so two API processes rotating at once don't interleave."""
    return db.scalars(
        select(InstanceSetting)
        .order_by(InstanceSetting.name)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


def upsert(db: Session, *, name: str, key_id: str, nonce: bytes, ciphertext: bytes) -> None:
    statement = insert(InstanceSetting).values(
        name=name, key_id=key_id, nonce=nonce, ciphertext=ciphertext
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[InstanceSetting.name],
            set_={
                "key_id": statement.excluded.key_id,
                "nonce": statement.excluded.nonce,
                "ciphertext": statement.excluded.ciphertext,
                "updated_at": func.now(),
            },
        )
    )
