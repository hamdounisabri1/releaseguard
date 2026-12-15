"""The structured answer the model must give for a failed deployment (guide §12.2).

The model's text is untrusted: it is stored only after it parses into ``FailureAnalysis``.
Anything else (invalid JSON, a missing or extra field, a bad enum, a wrong length) is
rejected and recorded as "analysis unavailable"; raw output is never stored or shown.
"""

import json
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
from app.models.enums import AIFailureCategory, AISeverity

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
