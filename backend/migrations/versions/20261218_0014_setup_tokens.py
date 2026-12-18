"""setup_tokens (SCRUM-129, ADR-0009).

Written by hand. Not a tenant table: the first-run setup token exists before any workspace does.
One row (``id = 1``); only the token's SHA-256 is stored, and ``used_at`` marks it used up.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-18 10:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "setup_tokens",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_setup_tokens_single_row")),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32", name=op.f("ck_setup_tokens_token_hash_length")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_tokens")),
    )


def downgrade() -> None:
    op.drop_table("setup_tokens")
