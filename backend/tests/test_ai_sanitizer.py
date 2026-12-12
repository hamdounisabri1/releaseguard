"""Log sanitizer: secrets are redacted before anything leaves the system, the excerpt is bounded.

Fixture secrets are built at runtime so gitleaks (default rules, no allowlist) sees no literal.
"""

import time

import pytest

from app.services.ai.sanitizer import (
    MAX_INPUT_CHARS,
    REDACTED,
    TRUNCATED_MARKER,
    redact,
    sanitize_log,
    select_excerpt,
)

GH_TOKEN = "gh" + "p_" + "A1" * 18
GH_OAUTH = "gh" + "o_" + "b2" * 18
GH_PAT = "github" + "_pat_" + "11AAAAAA0" + "x" * 30
ANTHROPIC = "sk" + "-ant-" + "api03-" + "Zz9" * 12
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
SLACK = "xo" + "xb-" + "1234567890-abcdefghij"
JWT = "ey" + "Jhbc.ey" + "Jzdwi.c2lnbmF0dXJl"
PASSWORD = "hunter2" + "-correct-horse"
OPENAI_PROJECT = "sk" + "-proj-" + "Ab_c-D9" * 6
GOOGLE = "AI" + "za" + "Sy" + "B9" * 16 + "c"
STRIPE = "sk" + "_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
GITLAB = "gl" + "pat-" + "xY7" * 7
NPM = "np" + "m_" + "k3" * 18
PYPI = "py" + "pi-AgEIcHlwaS5vcmc" + "Q1w2" * 6
DOCKER = "dc" + "kr_pat_" + "Zq8" * 8
EMAIL = "jane.doe" + "@example.com"
PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
PEM_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
PEM = (
    "-----BEGIN " + "PRIVATE KEY-----\n" + PEM_BODY + "\n" + PEM_BODY[::-1] + "\n"
    "-----END " + "PRIVATE KEY-----"
)

# (line containing the secret, the secret substring that must be gone)
CASES = {
    "github_token": (f"using {GH_TOKEN} now", GH_TOKEN),
    "github_oauth": (f"token was {GH_OAUTH}", GH_OAUTH),
    "github_pat": (f"login {GH_PAT}", GH_PAT),
    "anthropic": (f"key {ANTHROPIC}", ANTHROPIC),
    "aws": (f"AWS id {AWS} loaded", AWS),
    "slack": (f"webhook {SLACK}", SLACK),
    "jwt": (f"session {JWT}", JWT),
    "bearer": (f"Authorization: Bearer {GH_TOKEN[:12]}abcdef0123", "abcdef0123"),
    "basic": ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
    "url_userinfo": (f"git clone https://deploy:{PASSWORD}@git.example.org/r.git", PASSWORD),
    "password": (f"password={PASSWORD}", PASSWORD),
    "password_colon": (f"DB_PASSWORD: {PASSWORD}", PASSWORD),
    "quoted_value": (f'secret = "{PASSWORD} with spaces"', PASSWORD),
    "json_value": (f'{{"api_key": "{PASSWORD}", "n": 1}}', PASSWORD),
    "env_name": (f"AWS_SECRET_ACCESS_KEY={PASSWORD}", PASSWORD),
    "upper_case": (f"PASSWD={PASSWORD}", PASSWORD),
    "email": (f"author {EMAIL} pushed", EMAIL),
    "openai_project": (f"OPENAI_KEY {OPENAI_PROJECT}", OPENAI_PROJECT),
    "google": (f"maps {GOOGLE} loaded", GOOGLE),
    "stripe": (f"charge with {STRIPE}", STRIPE),
    "gitlab": (f"clone {GITLAB}", GITLAB),
    "npm": (f"registry {NPM}", NPM),
    "pypi": (f"upload {PYPI}", PYPI),
    "docker": (f"login {DOCKER}", DOCKER),
    "url_slash_in_password": (f"postgres://app:pa/{PASSWORD}@db:5432/x", PASSWORD),
    "url_at_in_password": (f"postgres://app:p@{PASSWORD}@db:5432/x", PASSWORD),
    "flag_with_space": (f"mysql -u root --password {PASSWORD}", PASSWORD),
    "short_flag_with_space": (f"tool -token {PASSWORD} --verbose", PASSWORD),
    "fat_arrow": (f'{{"password" => "{PASSWORD}"}}', PASSWORD),
    "walrus": (f"API_TOKEN := {PASSWORD}", PASSWORD),
    "escaped_quote": (f'secret = "a\\"{PASSWORD} b"', PASSWORD),
    "cookie": (f"> Cookie: rg_session={PASSWORD}; theme=dark", PASSWORD),
    "set_cookie": (f"< Set-Cookie: session={PASSWORD}; Path=/; HttpOnly", PASSWORD),
    "add_mask": (f"::add-mask::{PASSWORD}", PASSWORD),
    "cookie_env": (f"SESSION_COOKIE={PASSWORD}", PASSWORD),
    "cookies_repr": (f"cookies={{'rg_session': '{PASSWORD}'}}", PASSWORD),
    "cookies_json": (f'"cookies": {{"rg_session": "{PASSWORD}"}}', PASSWORD),
    "url_after_underscore": (f"X_https://u:{PASSWORD}@h.example", PASSWORD),
    "url_after_digit": (f"1https://u:{PASSWORD}@h.example", PASSWORD),
    "private_key_name": (f"private_key: {PASSWORD}", PASSWORD),
    "credentials": (f"CREDENTIALS={PASSWORD}", PASSWORD),
    "passphrase": (f"GPG_PASSPHRASE={PASSWORD}", PASSWORD),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_pattern_is_redacted(name: str) -> None:
    line, secret = CASES[name]
    out = redact(line)
    assert secret not in out
    assert REDACTED in out


def test_private_key_block_is_redacted_whole() -> None:
    out = redact(f"before\n{PEM}\nafter")
    assert PEM_BODY not in out
    assert PEM_BODY[::-1] not in out
    assert "BEGIN" not in out
    assert out.startswith("before\n") and out.endswith("\nafter" if "END" in out else "")


def test_rsa_and_pgp_key_headers_are_redacted() -> None:
    for kind in ("RSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "PGP PRIVATE KEY BLOCK"):
        text = f"-----BEGIN {kind}-----\n{PEM_BODY}\n-----END {kind}-----\nok"
        out = redact(text)
        assert PEM_BODY not in out
        assert out.endswith("ok")


def test_unterminated_private_key_is_redacted_to_the_end() -> None:
    out = redact(f"x\n{PEM_BEGIN}\n{PEM_BODY}\nstill key material")
    assert PEM_BODY not in out
    assert "still key material" not in out


def test_private_key_with_its_start_cut_off_is_redacted() -> None:
    out = redact(f"{PEM_BODY}\n{PEM_BODY}\n-----END PRIVATE KEY-----\nafter")
    assert PEM_BODY not in out
    assert out.endswith("after")


def test_key_with_a_short_last_line_and_its_start_cut_off_is_redacted() -> None:
    out = redact(f"{PEM_BODY}\n{PEM_BODY[:30]}\nAB==\n-----END RSA PRIVATE KEY-----\nafter")
    assert out == f"{REDACTED}\nafter"


def test_pgp_key_with_blank_and_checksum_lines_and_its_start_cut_off_is_redacted() -> None:
    body = f"Version: 2\n\n{PEM_BODY}\n{PEM_BODY[:9]}\n=Ab3x\n"
    out = redact(body + "-----END PGP PRIVATE KEY BLOCK-----")
    assert out == REDACTED


def test_timestamped_key_with_its_start_cut_off_is_redacted() -> None:
    stamp = "2026-12-12T10:00:00.0000000Z "
    lines = [f"{stamp}{PEM_BODY}", f"{stamp}{PEM_BODY[:12]}", f"{stamp}-----END PRIVATE KEY-----"]
    out = redact("\n".join([f"{stamp}Run deploy", *lines]))
    assert PEM_BODY[:12] not in out
    assert out == f"{stamp}Run deploy\n{REDACTED}"


def test_url_keeps_scheme_and_host() -> None:
    out = redact(f"fetch https://u:{PASSWORD}@host.example.org/path")
    assert out == f"fetch https://{REDACTED}@host.example.org/path"


def test_a_long_url_password_is_redacted_whole() -> None:
    secret = "Lp9" * 200
    out = redact(f"git remote add origin https://ci:{secret}/x@{secret}@git.example.org/r.git")
    assert secret not in out
    assert out == f"git remote add origin https://{REDACTED}@git.example.org/r.git"


def test_two_urls_on_one_line_are_redacted_separately() -> None:
    out = redact(f"from https://a:{PASSWORD}@one.example to ssh://b:{PASSWORD}@two.example")
    assert out == f"from https://{REDACTED}@one.example to ssh://{REDACTED}@two.example"


def test_redact_is_idempotent() -> None:
    text = "\n".join(line for line, _ in CASES.values()) + "\n" + PEM
    once = redact(text)
    assert redact(once) == once


def test_ordinary_text_is_left_alone() -> None:
    text = "Step 4/9: npm test\n  12 passing (3s)\nBuild finished"
    assert redact(text) == text


def test_excerpt_keeps_the_error_line_and_context() -> None:
    lines = [f"line {i}" for i in range(100)]
    lines[50] = "##[error]Process completed with exit code 1."
    out = select_excerpt(lines)
    assert out == lines[30:71]


def test_excerpt_at_the_start_of_the_log() -> None:
    lines = ["Traceback (most recent call last):"] + [f"l{i}" for i in range(50)]
    assert select_excerpt(lines) == lines[:21]


def test_first_matching_line_wins() -> None:
    lines = [f"l{i}" for i in range(80)]
    lines[10] = "FAILED test_a"
    lines[70] = "Error: later"
    out = select_excerpt(lines, context=2)
    assert out == lines[8:13]


def test_without_an_error_the_tail_is_used() -> None:
    lines = [f"l{i}" for i in range(200)]
    assert select_excerpt(lines) == lines[-60:]


def test_sanitize_selects_error_window() -> None:
    raw = "\n".join(["early noise"] * 100 + ["Error: boom"] + [f"after {i}" for i in range(100)])
    result = sanitize_log(raw)
    assert not result.truncated
    out = result.text.split("\n")
    assert len(out) == 41
    assert out[20] == "Error: boom"
    assert "early noise" in out[0]


def test_cap_holds_and_marks_truncated() -> None:
    raw = "\n".join(["Error: boom"] + ["x" * 100 for _ in range(100)])
    result = sanitize_log(raw, max_chars=500, context=50)
    assert result.truncated
    assert len(result.text) <= 500
    assert "Error: boom" in result.text


def test_wide_window_narrows_to_keep_the_error_line() -> None:
    lines = ["a" * 200] * 30 + ["Error: boom"] + ["b" * 200] * 30
    result = sanitize_log("\n".join(lines), max_chars=1000, context=30)
    assert len(result.text) <= 1000
    assert "Error: boom" in result.text


def test_tail_mode_keeps_the_end_when_capped() -> None:
    raw = "\n".join(f"step {i} " + "x" * 50 for i in range(300))
    result = sanitize_log(raw, max_chars=400)
    assert result.truncated
    assert len(result.text) <= 400
    assert result.text.startswith(TRUNCATED_MARKER)
    assert result.text.endswith("step 299 " + "x" * 50)


def test_one_huge_line_is_cut_to_the_cap() -> None:
    result = sanitize_log("Error: " + "y" * 50_000, max_chars=300)
    assert len(result.text) <= 300
    assert result.truncated


def test_a_cut_line_ends_with_the_marker() -> None:
    result = sanitize_log("Error: " + "y" * 50_000, max_chars=300)
    assert result.text.endswith(TRUNCATED_MARKER)


def test_empty_log() -> None:
    result = sanitize_log("")
    assert result.text == ""
    assert not result.truncated


def test_ansi_codes_are_stripped_and_cannot_hide_a_secret() -> None:
    split = GH_TOKEN[:10] + "\x1b[0m" + GH_TOKEN[10:]
    raw = f"\x1b[31;1mError: bad\x1b[0m\nuse {split}"
    out = sanitize_log(raw).text
    assert "\x1b" not in out
    assert GH_TOKEN not in out
    assert out.startswith("Error: bad")


def test_secret_straddling_the_excerpt_edge_is_gone() -> None:
    lines = ["noise"] * 30 + ["Error: boom"] + ["noise"] * 30
    lines[10] = PEM_BEGIN
    lines[11] = PEM_BODY
    lines[12] = PEM_BODY[::-1]
    lines[13] = "-----END PRIVATE KEY-----"
    lines[11 + 10] = f"password={PASSWORD}"  # exactly on the window's first line
    out = sanitize_log("\n".join(lines)).text
    assert PEM_BODY not in out
    assert PASSWORD not in out


def test_only_the_last_input_chars_are_read() -> None:
    raw = "Error: old\n" + "z" * (MAX_INPUT_CHARS + 10)
    assert "old" not in sanitize_log(raw, max_chars=100).text


def test_the_line_cut_by_the_input_cap_is_dropped() -> None:
    tail = GH_TOKEN[6:] + "\nok line\n##[error]boom"
    raw = "z" * MAX_INPUT_CHARS + "ghp_" + GH_TOKEN[4:6] + tail
    out = sanitize_log(raw).text
    assert GH_TOKEN[6:] not in out
    assert "ok line" in out


def test_a_capped_log_with_no_line_break_left_is_empty() -> None:
    assert sanitize_log("y" * (MAX_INPUT_CHARS + 10)).text == ""


def test_no_fixture_secret_survives_sanitize_log() -> None:
    lines = ["context"] * 5 + [line for line, _ in CASES.values()] + PEM.split("\n")
    lines.insert(8, "##[error]Process completed with exit code 1.")
    out = sanitize_log("\n".join(lines), max_chars=100_000).text
    for name, (_, secret) in CASES.items():
        assert secret not in out, name
    assert PEM_BODY not in out


@pytest.mark.parametrize(
    "unit",
    [
        "z",
        "a@",
        "eyJ",
        "password",
        PEM_BEGIN + "\n",
        "-----END PRIVATE KEY-----\n",
        "https://",
        "Authorization: ",
        "AAAAAAAAAAAAAAAAAAAA\n",
        'password=" x ',
        "--password ",
        "Set-Cookie: ",
        "::add-mask::",
        "a://",
        "a.",
        "-----END PRIVATE KEY-----\nAB\n",
        "secret => ",
    ],
)
def test_pathological_logs_are_redacted_in_linear_time(unit: str) -> None:
    raw = unit * (MAX_INPUT_CHARS // len(unit))
    started = time.monotonic()
    sanitize_log(raw)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    "line",
    [
        f'body {{\\"password\\":\\"{PASSWORD}\\"}}',
        f'body {{\\"client_secret\\": \\"a {PASSWORD}\\"}}',
        f"Authorization: ApiKey {PASSWORD}",
        f"Authorization: Splunk {PASSWORD}",
        "cu" + f'rl -H "Authorization: ApiKey {PASSWORD}" https://example.org',
        f'{{"Authorization": "ApiKey {PASSWORD}"}}',
        f"AccountName=x;AccountKey={PASSWORD};EndpointSuffix=y",
        f"GET https://x.example.org/b?sv=1&sig={PASSWORD}&se=2",
        f"https://x.example.org/o?X-Amz-Signature={PASSWORD}",
        "cu" + f"rl -u admin:{PASSWORD} https://example.org",
        "cu" + f'rl -sS --user "admin:{PASSWORD}" https://example.org',
        f"docker login -u bot -p {PASSWORD} ghcr.io",
        f"mysql -uroot -p{PASSWORD} db",
        f"DB_PASS={PASSWORD}",
        f"tool --pass {PASSWORD}",
        f"//registry.npmjs.org/:_auth={PASSWORD}",
        f"passphrase: correct horse {PASSWORD}",
        "https://hooks." + f"slack.com/services/T000/B000/{PASSWORD}",
        "secret is wh" + f"sec_{PASSWORD.replace('-', '')}",
        "key S" + f"G.{PASSWORD}.{PASSWORD}",
        "client-key-data: LS0tLS1CRUdJT" + PASSWORD.replace("-", ""),
        "---- BEGIN SSH2 ENCRYPTED " + f"PRIVATE KEY ----\n{PASSWORD}\n---- END SSH2 "
        "ENCRYPTED PRIVATE KEY ----",
        f"    {PEM_BODY}{PASSWORD.replace('-', '')}\n    -----END " + "PRIVATE KEY-----",
    ],
)
def test_review_found_forms_are_redacted(line: str) -> None:
    result = redact(line)
    assert PASSWORD not in result and PASSWORD.replace("-", "") not in result
    assert redact(result) == result


def test_a_quoted_auth_header_keeps_the_rest_of_the_command() -> None:
    line = "cu" + f'rl -H "Authorization: ApiKey {PASSWORD}" https://example.org'
    assert redact(line) == "cu" + f'rl -H "Authorization: {REDACTED}" https://example.org'


def test_a_mentioned_key_header_keeps_the_failure() -> None:
    log = f"expected a line {PEM_BEGIN} in KEY\n{PEM_BODY}\n##[error]real failure"
    assert "##[error]real failure" in redact(log) and PEM_BODY not in redact(log)


@pytest.mark.parametrize("label", ["secret:", "token:", "password:", "Authorization:"])
def test_a_bare_label_keeps_the_next_failure_line(label: str) -> None:
    assert "##[error]boom" in redact(f"Loading {label}\n##[error]boom")


def test_a_long_failure_line_keeps_its_marker() -> None:
    result = sanitize_log("x " * 10_000 + "Error: cannot find module", max_chars=2_000)
    assert "Error: cannot find module" in result.text and len(result.text) <= 2_000


@pytest.mark.parametrize(
    "unit",
    [
        "-----END " + "PRIVATE KEY-----",
        PEM_BEGIN,
        "curl ",
        "docker login ",
        'password=\\"',
        "authorization:",
    ],
)
def test_new_patterns_stay_linear(unit: str) -> None:
    started = time.perf_counter()
    redact(unit * (MAX_INPUT_CHARS // len(unit)))
    assert time.perf_counter() - started < 5


def test_key_lines_after_a_failure_line_inside_an_open_block_are_redacted() -> None:
    log = f"{PEM_BEGIN}\n{PEM_BODY}\nError: write failed\n{PEM_BODY[::-1]}\n{PEM_BODY}\ndone"
    out = redact(log)
    assert PEM_BODY not in out and PEM_BODY[::-1] not in out
    assert "Error: write failed" in out and out.endswith("done")


@pytest.mark.parametrize("label", ["Authorization:", '"authorization":', "Authorization="])
def test_an_authorization_value_on_the_next_line_is_redacted(label: str) -> None:
    out = redact(f"{label}\n  ApiKey {PASSWORD}\nnext")
    assert PASSWORD not in out and out.endswith("next")
