"""worker_heartbeats (SCRUM-131).

Written by hand. Not a tenant table: one row per worker process, upserted every 15 s with its
last GitHub reachability check (a status and a reason code, never exception text). Pruned by the
worker's retention sweep.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-20 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "'reachable', 'unreachable', 'not_configured'"


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("github_status", sa.String(length=20), nullable=True),
        sa.Column("github_reason", sa.String(length=50), nullable=True),
        sa.Column("github_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            f"github_status IN ({STATUSES})", name=op.f("ck_worker_heartbeats_github_status")
        ),
        sa.PrimaryKeyConstraint("worker_id", name=op.f("pk_worker_heartbeats")),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
