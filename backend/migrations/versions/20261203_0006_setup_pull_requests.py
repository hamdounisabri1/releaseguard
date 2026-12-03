"""Setup pull requests (SCRUM-119).

Written by hand. ``setup_pull_requests`` holds one row per application: the pull request the
worker opens (and on a retry updates) from ``releaseguard/setup`` against the default branch
(ADR-0008). It points at ``applications`` through the composite FK; ``request_count`` numbers
the requests so a stale job attempt can't overwrite a newer one.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "setup_pull_requests",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("deploy_method", sa.String(length=20), nullable=False),
        sa.Column("request_count", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "head_branch",
            sa.String(length=255),
            server_default="releaseguard/setup",
            nullable=False,
        ),
        sa.Column("base_branch", sa.String(length=255), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("pr_url", sa.String(length=2048), nullable=True),
        sa.Column("permission_url", sa.String(length=2048), nullable=True),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('requested', 'opened', 'needs_permission', 'failed')",
            name=op.f("ck_setup_pull_requests_status"),
        ),
        sa.CheckConstraint(
            "deploy_method IN ('ssh_compose', 'custom')",
            name=op.f("ck_setup_pull_requests_deploy_method"),
        ),
        sa.CheckConstraint("request_count >= 1", name=op.f("ck_setup_pull_requests_request_count")),
        sa.CheckConstraint(
            "head_branch = 'releaseguard/setup'", name=op.f("ck_setup_pull_requests_head_branch")
        ),
        sa.CheckConstraint(
            "pr_number IS NULL OR pr_number > 0", name=op.f("ck_setup_pull_requests_pr_number")
        ),
        sa.ForeignKeyConstraint(
            ["application_id", "workspace_id"],
            ["applications.id", "applications.workspace_id"],
            name=op.f("fk_setup_pull_requests_application_id_applications"),
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_setup_pull_requests_requested_by_users"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_setup_pull_requests_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_pull_requests")),
        sa.UniqueConstraint("application_id", name=op.f("uq_setup_pull_requests_application_id")),
    )


def downgrade() -> None:
    op.drop_table("setup_pull_requests")
