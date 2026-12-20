"""github_app_registrations (SCRUM-130, ADR-0009).

Written by hand. Not a tenant table: the GitHub App belongs to the installation. One row per run
of the manifest flow; only the SHA-256 of the single-use ``state`` is stored, and GitHub's
manifest ``code`` only while the worker converts it.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-20 10:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "'awaiting_callback', 'converting', 'succeeded', 'failed'"


def _now_column(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "github_app_registrations",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("state_hash", sa.LargeBinary(), nullable=True),
        sa.Column("state_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code", sa.String(length=128), nullable=True),
        sa.Column("failure_reason", sa.String(length=50), nullable=True),
        sa.Column("app_slug", sa.String(length=100), nullable=True),
        _now_column("created_at"),
        _now_column("updated_at"),
        sa.CheckConstraint(
            f"status IN ({STATUSES})", name=op.f("ck_github_app_registrations_status")
        ),
        sa.CheckConstraint(
            "code IS NULL OR status = 'converting'",
            name=op.f("ck_github_app_registrations_code_only_converting"),
        ),
        sa.CheckConstraint(
            "state_hash IS NULL OR octet_length(state_hash) = 32",
            name=op.f("ck_github_app_registrations_state_hash_length"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_github_app_registrations_workspace_id_workspaces"),
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name=op.f("fk_github_app_registrations_requested_by_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
            name=op.f("fk_github_app_registrations_session_id_sessions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_github_app_registrations")),
    )
    op.create_index(
        "uq_github_app_registrations_converting",
        "github_app_registrations",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'converting'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_github_app_registrations_converting",
        table_name="github_app_registrations",
        postgresql_where=sa.text("status = 'converting'"),
    )
    op.drop_table("github_app_registrations")
