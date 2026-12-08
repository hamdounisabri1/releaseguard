"""approval_decisions (SCRUM-54).

Written by hand. One row per reviewer decision on a deployment, unique per (deployment,
reviewer) and append-only (triggers reuse ``forbid_history_mutation()`` from revision 0001).
The workspace setting ``block_self_approval`` lives in ``workspaces.settings`` (JSONB), so it
needs no column.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approval_decisions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=10), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision IN ('approve', 'reject')", name=op.f("ck_approval_decisions_decision")
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id", "workspace_id"],
            ["deployments.id", "deployments.workspace_id"],
            name=op.f("fk_approval_decisions_deployment_id_deployments"),
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_id"], ["users.id"], name=op.f("fk_approval_decisions_reviewer_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_approval_decisions_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_decisions")),
        sa.UniqueConstraint(
            "deployment_id",
            "reviewer_id",
            name="uq_approval_decisions_deployment_id_reviewer_id",
        ),
    )
    op.execute(
        "CREATE TRIGGER approval_decisions_append_only BEFORE UPDATE OR DELETE "
        "ON approval_decisions FOR EACH ROW EXECUTE FUNCTION forbid_history_mutation()"
    )
    op.execute(
        "CREATE TRIGGER approval_decisions_no_truncate BEFORE TRUNCATE ON approval_decisions "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_history_mutation()"
    )


def downgrade() -> None:
    op.drop_table("approval_decisions")  # drops its triggers with it
