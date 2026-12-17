"""ai_release_notes (SCRUM-141).

Written by hand. One row per AI generation of release notes for a release, or the record that
none was possible (``status = 'unavailable'`` with an ``error_code``). The result columns are all
set when ``status = 'ok'`` (``highlights_json`` may be ``[]``) and all null otherwise (one CHECK).
The composite FK keeps a row in its release's workspace. Rows are append-only (triggers reuse
``forbid_history_mutation()`` from revision 0001).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-17 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RESULT_MATCHES_STATUS = (
    "(status = 'ok' AND error_code IS NULL AND title IS NOT NULL AND summary IS NOT NULL "
    "AND highlights_json IS NOT NULL) "
    "OR (status = 'unavailable' AND error_code IS NOT NULL AND title IS NULL "
    "AND summary IS NULL AND highlights_json IS NULL)"
)


def upgrade() -> None:
    op.create_table(
        "ai_release_notes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("release_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("model_provider", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=100), nullable=False),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("highlights_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'unavailable')", name=op.f("ck_ai_release_notes_status")
        ),
        sa.CheckConstraint(
            "analysis_version >= 1", name=op.f("ck_ai_release_notes_analysis_version")
        ),
        sa.CheckConstraint(
            RESULT_MATCHES_STATUS, name=op.f("ck_ai_release_notes_result_matches_status")
        ),
        sa.ForeignKeyConstraint(
            ["release_id", "workspace_id"],
            ["releases.id", "releases.workspace_id"],
            name=op.f("fk_ai_release_notes_release_id_releases"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_ai_release_notes_workspace_id_workspaces"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_release_notes")),
    )
    op.create_index(
        "ix_ai_release_notes_release_created",
        "ai_release_notes",
        ["release_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.execute(
        "CREATE TRIGGER ai_release_notes_append_only BEFORE UPDATE OR DELETE "
        "ON ai_release_notes FOR EACH ROW EXECUTE FUNCTION forbid_history_mutation()"
    )
    op.execute(
        "CREATE TRIGGER ai_release_notes_no_truncate BEFORE TRUNCATE ON ai_release_notes "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_history_mutation()"
    )


def downgrade() -> None:
    op.drop_table("ai_release_notes")  # drops its triggers and index with it
