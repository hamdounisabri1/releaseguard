"""The structured answer the model must give for a failed deployment (guide §12.2).

The model's text is untrusted: it is stored only after it parses into ``FailureAnalysis``.
Anything else (invalid JSON, a missing or extra field, a bad enum, a wrong length) is
rejected and recorded as "analysis unavailable"; raw output is never stored or shown.
"""

import json
import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from app.core.logging import get_logger
from app.models.ai import AIFailureReport, AIReleaseNotes
from app.models.enums import AIFailureCategory, AIReportStatus, AISeverity

logger = get_logger(__name__)

# Limits mirror what the report table and the UI can show. They are checked here, not in the
# JSON schema sent to the model (the provider's structured output ignores length keywords).
SUMMARY_MAX = 2000
CAUSE_MAX = 2000
ITEM_MAX = 500
EVIDENCE_MAX_ITEMS = 10
RECOMMENDATIONS_MAX_ITEMS = 10


def _storable(value: str) -> str:
    """Postgres text and JSONB refuse NUL and unpaired surrogates: reject them here, so the
    report is stored as unavailable instead of failing its insert."""
    if "\x00" in value or any("\ud800" <= char <= "\udfff" for char in value):
        raise ValueError("text holds a character that cannot be stored")
    return value


# Stripped first, so text made only of spaces counts as empty and is rejected.
_Summary = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=SUMMARY_MAX),
    AfterValidator(_storable),
]
_Cause = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=CAUSE_MAX),
    AfterValidator(_storable),
]
_Item = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=ITEM_MAX),
    AfterValidator(_storable),
]


class FailureAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: _Summary
    category: AIFailureCategory
    severity: AISeverity
    probable_cause: _Cause
    evidence: list[_Item] = Field(max_length=EVIDENCE_MAX_ITEMS)
    recommendations: list[_Item] = Field(min_length=1, max_length=RECOMMENDATIONS_MAX_ITEMS)


_STRING: dict[str, Any] = {"type": "string"}

# Hand-written (the provider accepts a subset of JSON Schema) and kept equal to the model by
# ``tests/test_ai_schema.py``: same properties, all required, same enums, no extra keys.
FAILURE_ANALYSIS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": _STRING,
        "category": {"type": "string", "enum": [c.value for c in AIFailureCategory]},
        "severity": {"type": "string", "enum": [s.value for s in AISeverity]},
        "probable_cause": _STRING,
        "evidence": {"type": "array", "items": _STRING},
        "recommendations": {"type": "array", "items": _STRING},
    },
    "required": [
        "summary",
        "category",
        "severity",
        "probable_cause",
        "evidence",
        "recommendations",
    ],
    "additionalProperties": False,
}


HIGHLIGHTS_MAX_ITEMS = 10
TITLE_MAX = 200
NOTES_HIGHLIGHTS_MAX_ITEMS = 20


class LogSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: _Summary
    highlights: list[_Item] = Field(min_length=1, max_length=HIGHLIGHTS_MAX_ITEMS)


class ReleaseNotes(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX),
        AfterValidator(_storable),
    ]
    summary: _Summary
    highlights: list[_Item] = Field(max_length=NOTES_HIGHLIGHTS_MAX_ITEMS)


LOG_SUMMARY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"summary": _STRING, "highlights": {"type": "array", "items": _STRING}},
    "required": ["summary", "highlights"],
    "additionalProperties": False,
}

RELEASE_NOTES_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": _STRING,
        "summary": _STRING,
        "highlights": {"type": "array", "items": _STRING},
    },
    "required": ["title", "summary", "highlights"],
    "additionalProperties": False,
}


SIMILAR_MAX_ITEMS = 10


class PastFailure(BaseModel):
    """One earlier ``ok`` report of the same application, as the comparison prompt sees it."""

    model_config = ConfigDict(frozen=True)

    deployment_id: uuid.UUID
    version: str
    category: AIFailureCategory
    severity: AISeverity
    summary: str
    probable_cause: str


class SimilarFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    deployment_id: uuid.UUID
    reason: _Item


class FailureComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: _Summary
    similar: list[SimilarFailure] = Field(max_length=SIMILAR_MAX_ITEMS)
    recurring_pattern: _Item | None


FAILURE_COMPARISON_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": _STRING,
        "similar": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"deployment_id": _STRING, "reason": _STRING},
                "required": ["deployment_id", "reason"],
                "additionalProperties": False,
            },
        },
        "recurring_pattern": {"type": ["string", "null"]},
    },
    "required": ["summary", "similar", "recurring_pattern"],
    "additionalProperties": False,
}

NO_COMPARABLE_FAILURES = "No comparable failures."


def _parse[M: BaseModel](model: type[M], text: str | None) -> M | None:
    """The model in the model's text, or ``None`` when it is not exactly the schema.

    Logs the reason code only, never the text or the validation error (they echo the input).
    """
    if not text:
        logger.warning("AI output rejected", reason="invalid_output")
        return None
    try:
        return model.model_validate(json.loads(text))
    except (ValidationError, ValueError, RecursionError):
        logger.warning("AI output rejected", reason="invalid_output")
        return None


def parse_failure_analysis(text: str | None) -> FailureAnalysis | None:
    return _parse(FailureAnalysis, text)


def parse_log_summary(text: str | None) -> LogSummary | None:
    return _parse(LogSummary, text)


def parse_release_notes(text: str | None) -> ReleaseNotes | None:
    return _parse(ReleaseNotes, text)


def parse_failure_comparison(text: str | None) -> FailureComparison | None:
    return _parse(FailureComparison, text)


class AIReportOut(BaseModel):
    """One stored report, as the API shows it. ``ok`` carries the analysis; ``unavailable`` has
    every result field ``null`` and a reason code in ``error_code`` (never raw model output).
    ``probable_cause`` is a model hypothesis, and the UI says so.
    """

    id: uuid.UUID
    deployment_id: uuid.UUID
    status: AIReportStatus
    error_code: str | None = Field(
        description="Why there is no analysis: `timeout`, `refused`, `truncated`, `empty`, "
        "`provider_error`, `invalid_output` or `logs_unavailable`. Null when `status` is `ok`."
    )
    model_provider: str
    model_id: str
    analysis_version: int
    summary: str | None
    category: AIFailureCategory | None
    severity: AISeverity | None
    probable_cause: str | None = Field(description="An AI-generated hypothesis, not a finding.")
    evidence: list[str] | None
    recommendations: list[str] | None
    created_at: datetime

    @classmethod
    def from_row(cls, row: AIFailureReport) -> "AIReportOut":
        return cls(
            id=row.id,
            deployment_id=row.deployment_id,
            status=AIReportStatus(row.status),
            error_code=row.error_code,
            model_provider=row.model_provider,
            model_id=row.model_id,
            analysis_version=row.analysis_version,
            summary=row.summary,
            category=AIFailureCategory(row.category) if row.category else None,
            severity=AISeverity(row.severity) if row.severity else None,
            probable_cause=row.probable_cause,
            evidence=list(row.evidence_json) if row.evidence_json is not None else None,
            recommendations=(
                list(row.recommendations_json) if row.recommendations_json is not None else None
            ),
            created_at=row.created_at,
        )


class AIAnalysisOut(BaseModel):
    enabled: bool = Field(
        description="Whether the server has an AI provider configured. When false there is never "
        "a report and a request is refused (`ai_disabled`)."
    )
    in_progress: bool = Field(
        description="An analysis job is waiting or running for this deployment."
    )
    report: AIReportOut | None = Field(
        description="The newest report, or null when none has been written yet."
    )


class AIReleaseNotesOut(BaseModel):
    """One stored draft of release notes, as the API shows it. ``ok`` carries the draft;
    ``unavailable`` has every result field ``null`` and a reason code in ``error_code`` (never
    raw model output). A draft is AI-generated and read-only: it never replaces the notes CI
    sent with the release.
    """

    id: uuid.UUID
    release_id: uuid.UUID
    status: AIReportStatus
    error_code: str | None = Field(
        description="Why there is no draft: `timeout`, `refused`, `truncated`, `empty`, "
        "`provider_error` or `invalid_output`. Null when `status` is `ok`."
    )
    model_provider: str
    model_id: str
    analysis_version: int
    title: str | None
    summary: str | None
    highlights: list[str] | None
    created_at: datetime

    @classmethod
    def from_row(cls, row: AIReleaseNotes) -> "AIReleaseNotesOut":
        return cls(
            id=row.id,
            release_id=row.release_id,
            status=AIReportStatus(row.status),
            error_code=row.error_code,
            model_provider=row.model_provider,
            model_id=row.model_id,
            analysis_version=row.analysis_version,
            title=row.title,
            summary=row.summary,
            highlights=list(row.highlights_json) if row.highlights_json is not None else None,
            created_at=row.created_at,
        )


class ReleaseNotesViewOut(BaseModel):
    enabled: bool = Field(
        description="Whether the server has an AI provider configured. When false there are "
        "never notes and a request is refused (`ai_disabled`)."
    )
    in_progress: bool = Field(
        description="A release-notes job is waiting or running for this release."
    )
    notes: AIReleaseNotesOut | None = Field(
        description="The newest draft, or null when none has been written yet."
    )
