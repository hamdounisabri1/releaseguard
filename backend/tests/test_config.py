import base64
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def no_env_file(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make Settings() read only os.environ, never the developer's repo-root .env."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_missing_site_origin_fails_fast(monkeypatch: pytest.MonkeyPatch, no_env_file: None) -> None:
    monkeypatch.delenv("SITE_ORIGIN", raising=False)
    with pytest.raises(ValidationError, match="site_origin"):
        Settings()


def test_validation_error_never_echoes_env_file_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Short and alone in the input: pydantic truncates a long input_value in the message, which
    # would hide the leak this test guards against.
    secret = "whsec-1234"  # noqa: S105 (test value)
    env_file = tmp_path / ".env"
    env_file.write_text(f"GITHUB_WEBHOOK_SECRET={secret}\n")
    monkeypatch.setitem(Settings.model_config, "env_file", env_file)
    for name in ("SITE_ORIGIN", "DATABASE_URL", "ENV", "CORS_ORIGINS", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError) as excinfo:
        Settings()
    assert "site_origin" in str(excinfo.value)
    assert secret not in str(excinfo.value)


def test_app_refuses_to_start_without_site_origin(
    monkeypatch: pytest.MonkeyPatch, no_env_file: None
) -> None:
    monkeypatch.delenv("SITE_ORIGIN", raising=False)
    with pytest.raises(ValidationError, match="site_origin"):
        create_app()


def test_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch, no_env_file: None) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("SITE_ORIGIN", "HTTP://LocalHost:3000/")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173, http://127.0.0.1:3000")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    settings = Settings()

    assert settings.site_origin == "http://localhost:3000"
    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:3000"]
    assert settings.log_level == "DEBUG"


def test_ai_settings_default_to_disabled_and_load_from_environment(
    monkeypatch: pytest.MonkeyPatch, no_env_file: None
) -> None:
    monkeypatch.setenv("SITE_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("AI_API_KEY", "")
    settings = Settings()
    assert settings.ai_api_key is None
    assert settings.ai_model == "claude-opus-5-5"
    assert settings.ai_timeout_seconds == 120
    create_app()  # loads with no AI variables

    monkeypatch.setenv("AI_API_KEY", "sk-ant-xyz")
    monkeypatch.setenv("AI_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "30")
    settings = Settings()
    assert isinstance(settings.ai_api_key, SecretStr)
    assert settings.ai_model == "claude-sonnet-5-5"
    assert "sk-ant-xyz" not in repr(settings)


def _ai_settings(**values: object) -> Settings:
    return Settings(_env_file=None, site_origin="http://localhost:3000", **values)  # type: ignore[arg-type]


def test_an_ai_timeout_longer_than_the_job_lease_is_refused() -> None:
    key = SecretStr("sk-ant-xyz")
    with pytest.raises(ValidationError, match="AI_TIMEOUT_SECONDS") as error:
        _ai_settings(ai_api_key=key, worker_job_lease_seconds=100)
    assert "sk-ant-xyz" not in str(error.value)
    # The runner cancels at 90% of 120 s = 108 s, which must hold the AI call, the 5 s minimum
    # log fetch and a 5 s margin: 98 s fits, 99 s doesn't.
    with pytest.raises(ValidationError):
        _ai_settings(ai_api_key=key, ai_timeout_seconds=99, worker_job_lease_seconds=120)
    _ai_settings(ai_api_key=key, ai_timeout_seconds=98, worker_job_lease_seconds=120)
    # Below 90% alone isn't enough: 50 s + the fetch overruns the 54 s cut-off of a 60 s lease.
    with pytest.raises(ValidationError):
        _ai_settings(ai_api_key=key, ai_timeout_seconds=50, worker_job_lease_seconds=60)
    _ai_settings(worker_job_lease_seconds=100)  # AI disabled: the timeout is unused


def _b64(byte: bytes) -> str:
    return base64.b64encode(byte * 32).decode()


FIRST_B64, SECOND_B64 = _b64(b"A"), _b64(b"B")  # 32 bytes of "A" and of "B"


def test_encryption_keys_are_decoded_and_blank_means_unset() -> None:
    assert _ai_settings().secrets_encryption_keys == (None, None)
    assert _ai_settings(secrets_encryption_key="  ").secrets_encryption_keys == (None, None)
    pair = {
        "secrets_encryption_key": FIRST_B64,
        "secrets_encryption_key_previous": SECOND_B64,
    }
    current, previous = _ai_settings(**pair).secrets_encryption_keys
    assert current == b"A" * 32
    assert previous == b"B" * 32


@pytest.mark.parametrize("bad", ["c2hvcnQ=", "not base64 at all!!", "A" * 100])
def test_a_malformed_encryption_key_is_refused_without_echoing_it(bad: str) -> None:
    with pytest.raises(ValidationError, match="32 random bytes") as error:
        _ai_settings(secrets_encryption_key=bad)
    assert bad not in str(error.value)


def test_the_previous_key_needs_a_different_current_key() -> None:
    with pytest.raises(ValidationError, match="SECRETS_ENCRYPTION_KEY_PREVIOUS") as error:
        _ai_settings(secrets_encryption_key_previous=SECOND_B64)
    assert SECOND_B64 not in str(error.value)
    same = {"secrets_encryption_key": FIRST_B64, "secrets_encryption_key_previous": FIRST_B64}
    with pytest.raises(ValidationError, match="SECRETS_ENCRYPTION_KEY_PREVIOUS"):
        _ai_settings(**same)


@pytest.mark.parametrize(
    "origin",
    [
        "localhost:3000",  # no scheme
        "ftp://example.com",
        "https://example.com/app",  # path
        "https://example.com?x=1",
        "https://user:pw@example.com",
        "https://example.com:99999",
        "null",
        "",
    ],
)
def test_invalid_site_origin_is_rejected(origin: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, site_origin=origin)


def test_invalid_cors_origin_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, site_origin="http://a.test", cors_origins=["not an origin"])


def test_production_requires_https_site_origin() -> None:
    with pytest.raises(ValidationError, match="https"):
        Settings(_env_file=None, env="production", site_origin="http://rg.example.com")


def test_private_health_urls_are_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="HEALTH_CHECK_ALLOW_PRIVATE"):
        Settings(
            _env_file=None,
            env="production",
            site_origin="https://rg.example.com",
            health_check_allow_private=True,
        )


def test_private_health_urls_are_allowed_locally_and_off_by_default() -> None:
    local = Settings(
        _env_file=None, env="local", site_origin="http://a.test", health_check_allow_private=True
    )
    default = Settings(_env_file=None, env="local", site_origin="http://a.test")

    assert local.health_check_allow_private is True
    assert default.health_check_allow_private is False


def test_unknown_env_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="staging", site_origin="https://rg.example.com")  # type: ignore[arg-type]


def test_unset_env_fails_closed(monkeypatch: pytest.MonkeyPatch, no_env_file: None) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("SITE_ORIGIN", "https://rg.example.com")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")

    settings = Settings()

    assert settings.env == "production"
    assert settings.allowed_origins == {"https://rg.example.com"}
    assert not settings.cors_enabled


def test_unset_env_still_requires_https(monkeypatch: pytest.MonkeyPatch, no_env_file: None) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("SITE_ORIGIN", "http://rg.example.com")

    with pytest.raises(ValidationError, match="https"):
        Settings()


@pytest.mark.parametrize("env", ["ci", "production"])
def test_cors_origins_ignored_outside_local(env: str) -> None:
    settings = Settings(
        _env_file=None,
        env=env,  # type: ignore[arg-type]
        site_origin="https://rg.example.com",
        cors_origins=["http://localhost:3000"],
    )

    assert settings.allowed_origins == {"https://rg.example.com"}
    assert not settings.cors_enabled


def test_cors_origins_only_widen_allowed_origins_in_local() -> None:
    local = Settings(
        _env_file=None,
        env="local",
        site_origin="http://localhost:8000",
        cors_origins=["http://localhost:3000"],
    )
    prod = Settings(
        _env_file=None,
        env="production",
        site_origin="https://rg.example.com",
        cors_origins=["http://localhost:3000"],
    )

    assert local.allowed_origins == {"http://localhost:8000", "http://localhost:3000"}
    assert local.cors_enabled
    assert prod.allowed_origins == {"https://rg.example.com"}
    assert not prod.cors_enabled


def test_login_throttle_defaults() -> None:
    settings = Settings(_env_file=None, site_origin="https://rg.example.com")

    assert settings.login_max_failures_per_account == 5
    assert settings.login_max_failures_per_ip == 30
    assert settings.login_throttle_window_seconds == 900
    assert settings.trusted_proxies == []


def test_trusted_proxies_parse_from_a_comma_separated_list(
    monkeypatch: pytest.MonkeyPatch, no_env_file: None
) -> None:
    monkeypatch.setenv("SITE_ORIGIN", "https://rg.example.com")
    monkeypatch.setenv("TRUSTED_PROXIES", "172.18.0.0/16, 10.0.0.5")

    assert Settings().trusted_proxies == ["172.18.0.0/16", "10.0.0.5/32"]


@pytest.mark.parametrize("value", ["*", "caddy", "10.0.0.0/33"])
def test_trusted_proxies_reject_anything_but_addresses(value: str) -> None:
    with pytest.raises(ValidationError, match="IP address or CIDR"):
        Settings(_env_file=None, site_origin="https://rg.example.com", trusted_proxies=[value])


@pytest.mark.parametrize("slug", ["Release_Guard", "-x", "a" * 40, "x/../y"])
def test_a_malformed_github_app_slug_fails_fast(no_env_file: None, slug: str) -> None:
    with pytest.raises(ValidationError, match="github_app_slug"):
        Settings(site_origin="http://localhost:3000", github_app_slug=slug)


def test_a_blank_github_app_slug_means_unset(no_env_file: None) -> None:
    settings = Settings(site_origin="http://localhost:3000", github_app_slug=" ")
    assert settings.github_app_slug is None


def test_missing_github_connect_settings_names_only_the_unset_ones(
    monkeypatch: pytest.MonkeyPatch, no_env_file: None
) -> None:
    for name in ("GITHUB_APP_SLUG", "GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    complete = Settings(
        site_origin="http://localhost:3000",
        github_app_slug="releaseguard-dev",
        github_app_client_id="Iv23example",
        github_app_client_secret=SecretStr("client-secret"),
    )
    assert complete.missing_github_connect_settings == ()

    # A blank value in .env counts as unset (`GITHUB_APP_CLIENT_SECRET=`), as it arrives there.
    monkeypatch.setenv("SITE_ORIGIN", "http://localhost:3000")
    monkeypatch.setenv("GITHUB_APP_SLUG", "releaseguard-dev")
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", " ")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "")
    assert Settings().missing_github_connect_settings == (
        "GITHUB_APP_CLIENT_ID",
        "GITHUB_APP_CLIENT_SECRET",
    )

    for name in ("GITHUB_APP_SLUG", "GITHUB_APP_CLIENT_ID", "GITHUB_APP_CLIENT_SECRET"):
        monkeypatch.delenv(name)
    assert Settings(site_origin="http://localhost:3000").missing_github_connect_settings == (
        "GITHUB_APP_SLUG",
        "GITHUB_APP_CLIENT_ID",
        "GITHUB_APP_CLIENT_SECRET",
    )
