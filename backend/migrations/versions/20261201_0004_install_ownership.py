"""GitHub installation ownership check (SCRUM-113).

Written by hand. ``sessions`` gets the install ``state`` it started (hash plus expiry, one per
session, cleared when claimed), and ``integrations`` keeps the callback's OAuth code only while
the link is pending, until the worker has exchanged it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01 10:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("github_install_state_hash", sa.LargeBinary()))
    op.add_column(
        "sessions", sa.Column("github_install_state_expires_at", sa.DateTime(timezone=True))
    )
    op.add_column("integrations", sa.Column("oauth_code", sa.String(length=255)))
    op.create_check_constraint(
        op.f("ck_integrations_oauth_code_pending"),
        "integrations",
        "oauth_code IS NULL OR status = 'pending'",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_integrations_oauth_code_pending"), "integrations", type_="check")
    op.drop_column("integrations", "oauth_code")
    op.drop_column("sessions", "github_install_state_expires_at")
    op.drop_column("sessions", "github_install_state_hash")
