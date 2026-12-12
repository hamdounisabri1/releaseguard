"""Every fixture secret, in every position of a log, must be gone from the sanitized text."""

import pytest

from app.services.ai.sanitizer import REDACTED, sanitize_log
from tests.ai_fixtures import SECRET_FIXTURES

ERROR_LINE = "##[error]Process completed with exit code 1."
FILLER = "step output line"
CAP = 8_000


def assert_no_secret(text: str, secret: str) -> None:
    assert secret not in text, "a fixture secret survived sanitizing"


def _log(position: str, line: str) -> str:
    before = [FILLER] * 60
    after = [FILLER] * 60
    if position == "before":
        before.insert(2, line)
    elif position == "inside":
        before.append(line)
    elif position == "after":
        after.append(line)
    elif position == "error_line":
        return "\n".join([*before, f"{ERROR_LINE} {line}", *after])
    return "\n".join([*before, ERROR_LINE, *after])


@pytest.mark.parametrize("position", ["before", "inside", "after", "error_line"])
@pytest.mark.parametrize(("name", "secret", "line"), SECRET_FIXTURES)
def test_no_secret_survives_in_any_position(
    name: str, secret: str, line: str, position: str
) -> None:
    result = sanitize_log(_log(position, line), max_chars=CAP, context=20)
    assert_no_secret(result.text, secret)
    if position in {"inside", "error_line"}:
        assert REDACTED in result.text


@pytest.mark.parametrize(("name", "secret", "line"), SECRET_FIXTURES)
def test_no_secret_survives_in_a_log_larger_than_the_cap(name: str, secret: str, line: str) -> None:
    filler = [FILLER] * 5_000
    raw = "\n".join([*filler, line, *filler, ERROR_LINE, line, *filler])
    assert len(raw) > CAP * 10
    result = sanitize_log(raw, max_chars=CAP, context=20)
    assert_no_secret(result.text, secret)
    assert len(result.text) <= CAP


@pytest.mark.parametrize(("name", "secret", "line"), SECRET_FIXTURES)
def test_no_secret_survives_without_an_error_line(name: str, secret: str, line: str) -> None:
    raw = "\n".join([*([FILLER] * 100), line])
    result = sanitize_log(raw, max_chars=CAP)
    assert_no_secret(result.text, secret)
    assert REDACTED in result.text


def test_the_assertion_helper_fails_on_an_unredacted_string() -> None:
    _, secret, line = SECRET_FIXTURES[0]
    with pytest.raises(AssertionError):
        assert_no_secret(f"log: {line}", secret)
