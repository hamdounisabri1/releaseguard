"""Repositories an installation can access (SCRUM-114).

Written by hand. ``installation_repositories`` is the worker's last listing of an installation's
repositories, for the "Connect repository" picker. It points at ``integrations`` through a
composite FK (``integrations`` gets the ``(id, workspace_id)`` unique key it needs), cascading on
delete. A disconnect keeps the integration row, so the service clears the list itself.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        op.f("uq_integrations_id_workspace_id"), "integrations", ["id", "workspace_id"]
    )
    op.create_table(
        "installation_repositories",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("owner", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("default_branch", sa.String(length=255), nullable=False),
        sa.Column("private", sa.Boolean(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "github_repository_id > 0",
            name=op.f("ck_installation_repositories_github_repository_id"),
        ),
        sa.ForeignKeyConstraint(
            ["integration_id", "workspace_id"],
            ["integrations.id", "integrations.workspace_id"],
            name=op.f("fk_installation_repositories_integration_id_integrations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_installation_repositories_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_installation_repositories")),
        sa.UniqueConstraint(
            "integration_id",
            "github_repository_id",
            name=op.f("uq_installation_repositories_integration_id_github_repository_id"),
        ),
    )
    op.create_index(
        "ix_installation_repositories_workspace_owner_name",
        "installation_repositories",
        ["workspace_id", "owner", "name"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_installation_repositories_workspace_owner_name",
        table_name="installation_repositories",
    )
    op.drop_table("installation_repositories")
    op.drop_constraint(op.f("uq_integrations_id_workspace_id"), "integrations", type_="unique")
