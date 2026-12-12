"""ai_failure_reports (SCRUM-83).

Written by hand. One row per AI analysis of a failed or unhealthy deployment, or the record that
none was possible (``status = 'unavailable'`` with an ``error_code``). The analysis columns are
all set when ``status = 'ok'`` and all null otherwise (one CHECK). The composite FK keeps a report
in its deployment's workspace. Rows are append-only (triggers reuse ``forbid_history_mutation()``
from revision 0001).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-12 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RESULT_MATCHES_STATUS = (
    "(status = 'ok' AND error_code IS NULL AND summary IS NOT NULL AND category IS NOT NULL "
    "AND severity IS NOT NULL AND probable_cause IS NOT NULL AND evidence_json IS NOT NULL "
    "AND recommendations_json IS NOT NULL) "
    "OR (status = 'unavailable' AND error_code IS NOT NULL AND summary IS NULL "
    "AND category IS NULL AND severity IS NULL AND probable_cause IS NULL "
    "AND evidence_json IS NULL AND recommendations_json IS NULL)"
)


def upgrade() -> None:
    op.create_table(
        "ai_failure_reports",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("model_provider", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=100), nullable=False),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=40), nullable=True),
        sa.Column("severity", sa.String(length=10), nullable=True),
        sa.Column("probable_cause", sa.Text(), nullable=True),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("recommendations_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'unavailable')", name=op.f("ck_ai_failure_reports_status")
        ),
        sa.CheckConstraint(
            "category IN ('build', 'test', 'dependency', 'configuration', 'permissions', "
            "'infrastructure', 'network', 'application_startup', 'health_check', 'timeout', "
            "'unknown')",
            name=op.f("ck_ai_failure_reports_category"),
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name=op.f("ck_ai_failure_reports_severity"),
        ),
        sa.CheckConstraint(
            "analysis_version >= 1", name=op.f("ck_ai_failure_reports_analysis_version")
        ),
        sa.CheckConstraint(
            RESULT_MATCHES_STATUS, name=op.f("ck_ai_failure_reports_result_matches_status")
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id", "workspace_id"],
            ["deployments.id", "deployments.workspace_id"],
            name=op.f("fk_ai_failure_reports_deployment_id_deployments"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_ai_failure_reports_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_failure_reports")),
    )
    op.create_index(
        "ix_ai_failure_reports_deployment_created",
        "ai_failure_reports",
        ["deployment_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.execute(
        "CREATE TRIGGER ai_failure_reports_append_only BEFORE UPDATE OR DELETE "
        "ON ai_failure_reports FOR EACH ROW EXECUTE FUNCTION forbid_history_mutation()"
    )
    op.execute(
        "CREATE TRIGGER ai_failure_reports_no_truncate BEFORE TRUNCATE ON ai_failure_reports "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_history_mutation()"
    )


def downgrade() -> None:
    op.drop_table("ai_failure_reports")  # drops its triggers and index with it
