"""The setup pull request's state on GitHub (SCRUM-120).

Written by hand. ``setup_pull_requests`` gains ``pr_state`` (``open``, ``closed`` or ``merged``,
as the worker last read it) and ``pr_checked_at``, so the connection checklist can say "setup
pull request merged" without a webhook. Rows already ``opened`` start as ``open``: the next
refresh corrects them.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("setup_pull_requests", sa.Column("pr_state", sa.String(length=10), nullable=True))
    op.add_column(
        "setup_pull_requests", sa.Column("pr_checked_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_setup_pull_requests_pr_state"),
        "setup_pull_requests",
        "pr_state IN ('open', 'closed', 'merged')",
    )
    op.execute("UPDATE setup_pull_requests SET pr_state = 'open' WHERE status = 'opened'")


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_setup_pull_requests_pr_state"), "setup_pull_requests", type_="check"
    )
    op.drop_column("setup_pull_requests", "pr_checked_at")
    op.drop_column("setup_pull_requests", "pr_state")
