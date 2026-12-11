"""health_checks.kind 'test' (SCRUM-126).

Written by hand. A ``test`` row is one on-demand request to an environment's health URL, made
while configuring it. It never changes the environment's health. The append-only trigger now
allows DELETE for ``scheduled`` and ``test`` rows (UPDATE and TRUNCATE are still refused;
retention stays scheduled-only).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11 09:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _function(kinds: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION forbid_health_check_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.kind IN ({kinds}) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION '% rows are append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def upgrade() -> None:
    op.drop_constraint(op.f("ck_health_checks_kind"), "health_checks", type_="check")
    op.create_check_constraint(
        op.f("ck_health_checks_kind"),
        "health_checks",
        "kind IN ('verification', 'scheduled', 'test')",
    )
    op.execute(_function("'scheduled', 'test'"))


def downgrade() -> None:
    # The old constraint can't hold test rows, and the old trigger would refuse to delete them.
    op.execute(_function("'scheduled', 'test'"))
    op.execute("DELETE FROM health_checks WHERE kind = 'test'")
    op.execute(_function("'scheduled'"))
    op.drop_constraint(op.f("ck_health_checks_kind"), "health_checks", type_="check")
    op.create_check_constraint(
        op.f("ck_health_checks_kind"),
        "health_checks",
        "kind IN ('verification', 'scheduled')",
    )
