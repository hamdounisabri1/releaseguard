"""AI failure analysis reports: one row per analysis of a failed or unhealthy deployment."""

import uuid
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, check_in
from app.models._columns import CreatedAt, UuidPk
from app.models.enums import AIFailureCategory, AIReportStatus, AISeverity

# ``ok`` ⇔ the whole analysis is stored and there is no error code; ``unavailable`` ⇔ nothing of
# the analysis is stored and ``error_code`` says why.
RESULT_MATCHES_STATUS = (
    "(status = 'ok' AND error_code IS NULL AND summary IS NOT NULL AND category IS NOT NULL "
    "AND severity IS NOT NULL AND probable_cause IS NOT NULL AND evidence_json IS NOT NULL "
    "AND recommendations_json IS NOT NULL) "
    "OR (status = 'unavailable' AND error_code IS NOT NULL AND summary IS NULL "
    "AND category IS NULL AND severity IS NULL AND probable_cause IS NULL "
    "AND evidence_json IS NULL AND recommendations_json IS NULL)"
)


class AIFailureReport(Base):
    """One analysis (or the record that none was possible). Read-only evidence for people: it
    never changes a deployment. Append-only: a trigger refuses UPDATE, DELETE and TRUNCATE.
    """

    __tablename__ = "ai_failure_reports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["deployment_id", "workspace_id"],
            ["deployments.id", "deployments.workspace_id"],
        ),
        check_in("status", AIReportStatus),
        check_in("category", AIFailureCategory),
        check_in("severity", AISeverity),
        CheckConstraint("analysis_version >= 1", name="analysis_version"),
        CheckConstraint(RESULT_MATCHES_STATUS, name="result_matches_status"),
        Index("ix_ai_failure_reports_deployment_created", "deployment_id", text("created_at DESC")),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    deployment_id: Mapped[uuid.UUID]
    status: Mapped[str] = mapped_column(String(12))
    # A reason code (``invalid_output``, ``provider_error``, …), never an exception message.
    error_code: Mapped[str | None] = mapped_column(String(32))
    model_provider: Mapped[str] = mapped_column(String(32))
    model_id: Mapped[str] = mapped_column(String(100))
    analysis_version: Mapped[int]
    summary: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(40))
    severity: Mapped[str | None] = mapped_column(String(10))
    probable_cause: Mapped[str | None] = mapped_column(Text)
    # ``none_as_null``: Python ``None`` is SQL NULL, not the JSON value ``null`` (the CHECK
    # distinguishes the two).
    evidence_json: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))
    recommendations_json: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[CreatedAt]


# Same rule as above: ``ok`` ⇔ the whole notes are stored (``highlights_json`` may be ``[]``) and
# there is no error code; ``unavailable`` ⇔ nothing is stored and ``error_code`` says why.
NOTES_RESULT_MATCHES_STATUS = (
    "(status = 'ok' AND error_code IS NULL AND title IS NOT NULL AND summary IS NOT NULL "
    "AND highlights_json IS NOT NULL) "
    "OR (status = 'unavailable' AND error_code IS NOT NULL AND title IS NULL "
    "AND summary IS NULL AND highlights_json IS NULL)"
)


class AIReleaseNotes(Base):
    """One generation of release notes for a release (or the record that none was possible).
    Read-only evidence for people: it never changes the release. Append-only: a trigger refuses
    UPDATE, DELETE and TRUNCATE.
    """

    __tablename__ = "ai_release_notes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["release_id", "workspace_id"],
            ["releases.id", "releases.workspace_id"],
        ),
        check_in("status", AIReportStatus),
        CheckConstraint("analysis_version >= 1", name="analysis_version"),
        CheckConstraint(NOTES_RESULT_MATCHES_STATUS, name="result_matches_status"),
        Index("ix_ai_release_notes_release_created", "release_id", text("created_at DESC")),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    release_id: Mapped[uuid.UUID]
    status: Mapped[str] = mapped_column(String(12))
    # A reason code (``invalid_output``, ``provider_error``, …), never an exception message.
    error_code: Mapped[str | None] = mapped_column(String(32))
    model_provider: Mapped[str] = mapped_column(String(32))
    model_id: Mapped[str] = mapped_column(String(100))
    analysis_version: Mapped[int]
    title: Mapped[str | None] = mapped_column(String(200))
    summary: Mapped[str | None] = mapped_column(Text)
    highlights_json: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[CreatedAt]
