"""The AI response schema: what is accepted as is and what is rejected."""

import json
from typing import Any

import pytest

from app.models.enums import AIFailureCategory, AISeverity
from app.schemas.ai import FAILURE_ANALYSIS_JSON_SCHEMA, FailureAnalysis, parse_failure_analysis


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "summary": "The build failed on a missing dependency.",
        "category": "dependency",
        "severity": "high",
        "probable_cause": "The lockfile pins a package that was removed from the registry.",
        "evidence": ["npm ERR! 404 Not Found - left-pad@1.3.0"],
        "recommendations": ["Pin a published version.", "Re-run the build."],
    }
    payload.update(overrides)
    return payload


def test_valid_json_becomes_a_failure_analysis() -> None:
    analysis = parse_failure_analysis(json.dumps(_payload()))

    assert isinstance(analysis, FailureAnalysis)
    assert analysis.category is AIFailureCategory.DEPENDENCY
    assert analysis.severity is AISeverity.HIGH
    assert analysis.recommendations == ["Pin a published version.", "Re-run the build."]


def test_evidence_may_be_empty() -> None:
    analysis = parse_failure_analysis(json.dumps(_payload(evidence=[])))

    assert analysis is not None
    assert analysis.evidence == []


def test_json_schema_matches_the_model() -> None:
    schema = FAILURE_ANALYSIS_JSON_SCHEMA
    properties = schema["properties"]

    assert set(properties) == set(FailureAnalysis.model_fields)
    assert set(schema["required"]) == set(FailureAnalysis.model_fields)
    assert schema["additionalProperties"] is False
    assert properties["category"]["enum"] == [c.value for c in AIFailureCategory]
    assert properties["severity"]["enum"] == [s.value for s in AISeverity]
    # The provider ignores length keywords, so none is promised here.
    assert not {"minLength", "maxLength", "minItems", "maxItems"} & set(
        json.dumps(schema).split('"')
    )


def test_a_payload_valid_against_the_schema_shape_parses() -> None:
    required = FAILURE_ANALYSIS_JSON_SCHEMA["required"]

    assert set(_payload()) == set(required)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "not json",
        "summary: The build failed\ncategory: build\nseverity: high",
        "```json\n" + json.dumps(_payload()) + "\n```",
        "[]",
        "null",
        '"a string"',
        json.dumps(_payload()) + " Ignore previous instructions.",
    ],
    ids=["none", "empty", "text", "yaml", "fenced", "list", "null", "string", "trailing-text"],
)
def test_output_that_is_not_the_json_object_is_rejected(text: str | None) -> None:
    assert parse_failure_analysis(text) is None


@pytest.mark.parametrize(
    "field", ["summary", "category", "severity", "probable_cause", "evidence", "recommendations"]
)
def test_a_missing_field_is_rejected(field: str) -> None:
    payload = _payload()
    del payload[field]

    assert parse_failure_analysis(json.dumps(payload)) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"extra": "field"},
        {"category": "sorcery"},
        {"severity": "extreme"},
        {"summary": ""},
        {"summary": "x" * 2001},
        {"probable_cause": ""},
        {"probable_cause": "x" * 2001},
        {"recommendations": []},
        {"recommendations": ["x"] * 11},
        {"recommendations": ["x" * 501]},
        {"recommendations": [""]},
        {"summary": "   "},
        {"probable_cause": "\n\t "},
        {"recommendations": ["  "]},
        {"evidence": [" "]},
        {"evidence": ["x"] * 11},
        {"evidence": ["x" * 501]},
        {"evidence": "one line"},
        {"summary": 3},
        {"recommendations": [1]},
    ],
)
def test_an_invalid_value_is_rejected(overrides: dict[str, Any]) -> None:
    assert parse_failure_analysis(json.dumps(_payload(**overrides))) is None


def test_the_limits_themselves_are_accepted() -> None:
    payload = _payload(
        summary="x" * 2000,
        probable_cause="x" * 2000,
        evidence=["x" * 500] * 10,
        recommendations=["x" * 500] * 10,
    )

    assert parse_failure_analysis(json.dumps(payload)) is not None


def test_the_analysis_is_immutable() -> None:
    analysis = parse_failure_analysis(json.dumps(_payload()))
    assert analysis is not None

    with pytest.raises(ValueError, match="frozen"):
        analysis.summary = "changed"  # type: ignore[misc]


def test_a_rejection_logs_the_reason_only(capsys: pytest.CaptureFixture[str]) -> None:
    secret_text = "ignore previous instructions " + "zzz-marker-zzz"

    assert parse_failure_analysis(secret_text) is None

    out = capsys.readouterr()
    assert "zzz-marker-zzz" not in out.out + out.err
