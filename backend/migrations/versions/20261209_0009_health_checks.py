"""health_checks (SCRUM-68).

Written by hand. One row per request to an environment's health URL: ``verification`` (while a
deployment is Verifying) or ``scheduled`` (the periodic check). Rows are never updated; a
verification row is never deleted either (it is the evidence for the deployment's final status),
but retention may delete scheduled rows after 14 days (SCRUM-70).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-09 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FORBID_HEALTH_CHECK_MUTATION = """
CREATE FUNCTION forbid_health_check_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.kind = 'scheduled' THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION '% rows are append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def upgrade() -> None:
    op.create_table(
        "health_checks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("outcome", sa.String(length=10), nullable=False),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("response_time_ms", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "kind IN ('verification', 'scheduled')", name=op.f("ck_health_checks_kind")
        ),
        sa.CheckConstraint(
            "outcome IN ('pass', 'fail', 'blocked')", name=op.f("ck_health_checks_outcome")
        ),
        sa.CheckConstraint(
            "http_status BETWEEN 100 AND 599", name=op.f("ck_health_checks_http_status")
        ),
        sa.CheckConstraint("response_time_ms >= 0", name=op.f("ck_health_checks_response_time_ms")),
        sa.ForeignKeyConstraint(
            ["deployment_id", "workspace_id"],
            ["deployments.id", "deployments.workspace_id"],
            name=op.f("fk_health_checks_deployment_id_deployments"),
        ),
        sa.ForeignKeyConstraint(
            ["environment_id", "workspace_id"],
            ["environments.id", "environments.workspace_id"],
            name=op.f("fk_health_checks_environment_id_environments"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_health_checks_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_health_checks")),
    )
    op.create_index(
        "ix_health_checks_environment_checked",
        "health_checks",
        ["environment_id", sa.literal_column("checked_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_health_checks_deployment_checked",
        "health_checks",
        ["deployment_id", "checked_at"],
        unique=False,
        postgresql_where=sa.text("deployment_id IS NOT NULL"),
    )
    op.create_index(
        "ix_health_checks_scheduled_checked",
        "health_checks",
        ["checked_at"],
        unique=False,
        postgresql_where=sa.text("kind = 'scheduled'"),
    )
    op.execute(FORBID_HEALTH_CHECK_MUTATION)
    op.execute(
        "CREATE TRIGGER health_checks_append_only BEFORE UPDATE OR DELETE ON health_checks "
        "FOR EACH ROW EXECUTE FUNCTION forbid_health_check_mutation()"
    )
    op.execute(
        "CREATE TRIGGER health_checks_no_truncate BEFORE TRUNCATE ON health_checks "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_health_check_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER health_checks_no_truncate ON health_checks")
    op.execute("DROP TRIGGER health_checks_append_only ON health_checks")
    op.execute("DROP FUNCTION forbid_health_check_mutation()")
    op.drop_table("health_checks")
