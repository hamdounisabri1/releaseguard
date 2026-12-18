"""instance_settings (SCRUM-128, ADR-0009).

Written by hand. Not a tenant table: encrypted instance-level settings (GitHub App credentials,
AI key), AES-256-GCM with ``SECRETS_ENCRYPTION_KEY``. ``name`` is the primary key and the
ciphertext's associated data; ``key_id`` says which key sealed the row (rotation).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-18 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAMES = (
    "'github_app_id', 'github_app_slug', 'github_app_client_id', 'github_app_client_secret', "
    "'github_app_private_key', 'github_webhook_secret', 'ai_api_key'"
)


def upgrade() -> None:
    op.create_table(
        "instance_settings",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(f"name IN ({NAMES})", name=op.f("ck_instance_settings_name")),
        sa.CheckConstraint(
            "octet_length(nonce) = 12", name=op.f("ck_instance_settings_nonce_length")
        ),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_instance_settings")),
    )


def downgrade() -> None:
    op.drop_table("instance_settings")
