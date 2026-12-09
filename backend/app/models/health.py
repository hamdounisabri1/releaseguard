"""Health check results: one row per request made to an environment's health URL."""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, check_in
from app.models._columns import CreatedAt, UuidPk
from app.models.enums import HealthCheckKind, HealthCheckOutcome


class HealthCheck(Base):
    """A verification (during a deployment) or scheduled check result. Never updated; a trigger
    also refuses to delete a verification row (they are the evidence for a deployment's final
    status), while retention may delete scheduled ones after 14 days.
    """

    __tablename__ = "health_checks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["environment_id", "workspace_id"],
            ["environments.id", "environments.workspace_id"],
        ),
        ForeignKeyConstraint(
            ["deployment_id", "workspace_id"],
            ["deployments.id", "deployments.workspace_id"],
        ),
        check_in("kind", HealthCheckKind),
        check_in("outcome", HealthCheckOutcome),
        CheckConstraint("http_status BETWEEN 100 AND 599", name="http_status"),
        CheckConstraint("response_time_ms >= 0", name="response_time_ms"),
        Index("ix_health_checks_environment_checked", "environment_id", text("checked_at DESC")),
        Index(
            "ix_health_checks_deployment_checked",
            "deployment_id",
            "checked_at",
            postgresql_where=text("deployment_id IS NOT NULL"),
        ),
        Index(
            "ix_health_checks_scheduled_checked",
            "checked_at",
            postgresql_where=text("kind = 'scheduled'"),
        ),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    environment_id: Mapped[uuid.UUID]
    deployment_id: Mapped[uuid.UUID | None]
    kind: Mapped[str] = mapped_column(String(20))
    outcome: Mapped[str] = mapped_column(String(10))
    checked_at: Mapped[CreatedAt]
    http_status: Mapped[int | None]
    response_time_ms: Mapped[int | None]
    # A reason code from the probe (``timeout``, ``unexpected_status``, …), never a message.
    error_message: Mapped[str | None] = mapped_column(String(64))
