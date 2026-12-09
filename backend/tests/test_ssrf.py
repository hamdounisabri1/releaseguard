"""SSRF guard for health URLs: the static save-time check, resolve-and-check, and the probe."""

import socket
import time
from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.ssrf import (
    MAX_RESPONSE_BYTES,
    HealthUrlRefusedError,
    ProbeResult,
    Resolver,
    check_health_url,
    probe,
    redact_health_url,
)

PUBLIC = "93.184.216.34"


def _resolving_to(*addresses: str) -> Resolver:
    def resolver(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolver


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://example.com/health", "scheme_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("javascript:alert(1)", "scheme_not_allowed"),
        ("https://user:pw@example.com/health", "userinfo_not_allowed"),
        ("https://user@example.com/health", "userinfo_not_allowed"),
        ("https:///health", "no_host"),
        ("https://example.com:0/health", "invalid_port"),
        ("https://example.com:99999/health", "invalid_url"),
        ("https://exa mple.com/health", "invalid_url"),
        ("", "invalid_url"),
        ("http://localhost/health", "address_not_allowed"),
        ("http://app.localhost./health", "address_not_allowed"),
        ("http://127.0.0.1/health", "address_not_allowed"),
        ("http://10.0.0.1/health", "address_not_allowed"),
        ("http://192.168.1.10/health", "address_not_allowed"),
        ("http://169.254.169.254/latest/meta-data", "address_not_allowed"),
        ("http://[::1]/health", "address_not_allowed"),
        ("http://[::ffff:127.0.0.1]/health", "address_not_allowed"),
        ("http://[::ffff:10.0.0.1]/health", "address_not_allowed"),
        ("http://[64:ff9b::a00:1]/health", "address_not_allowed"),
        ("http://[::7f00:1]/health", "address_not_allowed"),
        ("http://[::a00:1]/health", "address_not_allowed"),
        ("http://[fec0::1]/health", "address_not_allowed"),
        ("http://[fe80::1%25eth0]/health", "invalid_url"),
        ("http://224.0.0.1/health", "address_not_allowed"),
        ("http://0.0.0.0/health", "address_not_allowed"),
        ("http://2130706433/health", "invalid_host"),
        ("http://0x7f.1/health", "invalid_host"),
    ],
)
def test_static_check_refuses(url: str, reason: str) -> None:
    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url(url, allow_private=False)

    assert refused.value.reason == reason


def test_a_public_literal_is_accepted_without_dns() -> None:
    target = check_health_url(f"https://{PUBLIC}:8443/health?x=1", allow_private=False)

    assert (target.scheme, target.host, target.port, target.path_qs) == (
        "https",
        PUBLIC,
        8443,
        "/health?x=1",
    )
    assert target.address == PUBLIC


def test_a_hostname_is_accepted_statically_and_not_resolved() -> None:
    target = check_health_url("https://taskflow.example.com/health", allow_private=False)

    assert target.address is None
    assert target.port == 443
    assert target.path_qs == "/health"


@pytest.mark.parametrize(
    "url", ["http://10.0.0.5/health", "http://127.0.0.1:8000/healthz", "http://localhost/h"]
)
def test_allow_private_accepts_private_and_loopback(url: str) -> None:
    check_health_url(url, allow_private=True)


@pytest.mark.parametrize(
    "url", ["http://224.0.0.1/", "http://0.0.0.0/", "http://[ff02::1]/", "http://[::7f00:1]/"]
)
def test_allow_private_still_refuses_multicast_and_unspecified(url: str) -> None:
    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url(url, allow_private=True)

    assert refused.value.reason == "address_not_allowed"


def test_one_private_address_among_the_resolved_ones_refuses_the_host() -> None:
    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url(
            "https://rebind.example.com/",
            allow_private=False,
            resolver=_resolving_to(PUBLIC, "10.0.0.5"),
        )

    assert refused.value.reason == "address_not_allowed"


def test_resolved_public_addresses_are_accepted_and_the_first_is_pinned() -> None:
    target = check_health_url(
        "https://ok.example.com/",
        allow_private=False,
        resolver=_resolving_to(PUBLIC, "2606:2800:220:1:248:1893:25c8:1946"),
    )

    assert target.address == PUBLIC


@pytest.mark.parametrize("error", [socket.gaierror("nope"), OSError("down")])
def test_a_failing_resolver_is_unresolvable(error: OSError) -> None:
    def resolver(host: str, port: int) -> list[str]:
        raise error

    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url("https://x.example.com/", allow_private=False, resolver=resolver)

    assert refused.value.reason == "unresolvable"


def test_no_address_is_unresolvable() -> None:
    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url("https://x.example.com/", allow_private=False, resolver=_resolving_to())

    assert refused.value.reason == "unresolvable"


def test_the_refusal_never_carries_the_url() -> None:
    with pytest.raises(HealthUrlRefusedError) as refused:
        check_health_url("https://u:secret@example.com/?token=abc", allow_private=False)

    assert "secret" not in str(refused.value) and "token" not in str(refused.value)


class _Body(httpx.AsyncByteStream):
    def __init__(self, content: bytes) -> None:
        self.content = content

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.content


class Recorder:
    """An httpx transport that records what was sent and answers with ``respond``."""

    def __init__(self, respond: httpx.Response | Exception) -> None:
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if isinstance(self.respond, Exception):
                raise self.respond
            if self.respond.is_stream_consumed:
                # A response built from text or bytes is already read; the probe streams it.
                return httpx.Response(
                    self.respond.status_code,
                    headers=self.respond.headers,
                    stream=_Body(self.respond.content),
                )
            return self.respond

        return httpx.MockTransport(handler)


async def _probe(
    recorder: Recorder,
    url: str = "https://taskflow.example.com/health",
    *,
    resolver: Resolver | None = None,
    expected_status: int = 200,
) -> ProbeResult:
    return await probe(
        url,
        expected_status=expected_status,
        timeout_ms=2000,
        allow_private=False,
        resolver=resolver or _resolving_to(PUBLIC),
        transport=recorder.transport(),
    )


async def test_a_matching_status_passes_and_the_pinned_ip_is_requested() -> None:
    recorder = Recorder(httpx.Response(200, text="ok"))

    result = await _probe(recorder, "https://taskflow.example.com:8443/health?a=1")

    assert result.outcome == "pass"
    assert result.http_status == 200
    assert result.response_time_ms is not None
    (request,) = recorder.requests
    assert request.url.host == PUBLIC
    assert request.url.port == 8443
    assert request.url.raw_path == b"/health?a=1"
    assert request.headers["Host"] == "taskflow.example.com:8443"
    assert request.extensions["sni_hostname"] == "taskflow.example.com"


async def test_an_ipv6_address_is_bracketed_in_the_pinned_url() -> None:
    recorder = Recorder(httpx.Response(200))

    result = await _probe(recorder, resolver=_resolving_to("2606:2800:220:1:248:1893:25c8:1946"))

    assert result.outcome == "pass"
    assert recorder.requests[0].url.host == "2606:2800:220:1:248:1893:25c8:1946"


async def test_an_unexpected_status_fails_with_its_code() -> None:
    result = await _probe(Recorder(httpx.Response(503)))

    assert (result.outcome, result.http_status, result.error) == ("fail", 503, "unexpected_status")


async def test_a_redirect_is_not_followed() -> None:
    recorder = Recorder(httpx.Response(302, headers={"Location": "http://10.0.0.5/admin"}))

    result = await _probe(recorder)

    assert (result.outcome, result.http_status, result.error) == ("fail", 302, "redirect_refused")
    assert len(recorder.requests) == 1  # the Location was never requested


async def test_a_redirect_is_a_pass_when_it_is_the_expected_status() -> None:
    result = await _probe(Recorder(httpx.Response(301)), expected_status=301)

    assert result.outcome == "pass"


async def test_a_timeout_fails_with_the_timeout_code() -> None:
    result = await _probe(Recorder(httpx.ConnectTimeout("slow")))

    assert (result.outcome, result.error) == ("fail", "timeout")
    assert result.http_status is None


async def test_a_connection_error_fails_without_its_message() -> None:
    result = await _probe(Recorder(httpx.ConnectError("secret host details")))

    assert (result.outcome, result.error) == ("fail", "connection_error")


async def test_a_host_that_resolves_to_a_private_address_is_blocked_and_nothing_is_sent() -> None:
    recorder = Recorder(httpx.Response(200))

    result = await _probe(recorder, resolver=_resolving_to("10.0.0.5"))

    assert (result.outcome, result.error) == ("blocked", "address_not_allowed")
    assert recorder.requests == []


async def test_an_unresolvable_host_is_blocked_and_nothing_is_sent() -> None:
    def resolver(host: str, port: int) -> list[str]:
        raise socket.gaierror("nope")

    recorder = Recorder(httpx.Response(200))

    result = await _probe(recorder, resolver=resolver)

    assert (result.outcome, result.error) == ("blocked", "unresolvable")
    assert recorder.requests == []


async def test_a_private_literal_url_is_blocked_at_request_time_too() -> None:
    recorder = Recorder(httpx.Response(200))

    result = await _probe(recorder, "http://169.254.169.254/")

    assert (result.outcome, result.error) == ("blocked", "address_not_allowed")
    assert recorder.requests == []


@pytest.mark.parametrize("status", [99, 600, 999])
async def test_a_status_outside_100_to_599_fails_as_invalid_status(status: int) -> None:
    result = await _probe(Recorder(httpx.Response(status)))

    assert (result.outcome, result.http_status, result.error) == ("fail", None, "invalid_status")


async def test_a_slow_dns_lookup_is_bounded_by_the_probe_timeout() -> None:
    def slow_resolver(host: str, port: int) -> list[str]:
        time.sleep(0.5)
        return [PUBLIC]

    recorder = Recorder(httpx.Response(200))
    started = time.monotonic()

    result = await probe(
        "https://taskflow.example.com/health",
        expected_status=200,
        timeout_ms=50,
        allow_private=False,
        resolver=slow_resolver,
        transport=recorder.transport(),
    )

    assert (result.outcome, result.error) == ("blocked", "unresolvable")
    assert time.monotonic() - started < 0.4
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("url", "redacted"),
    [
        ("https://example.com/health?key=secret#frag", "https://example.com/health"),
        ("https://example.com:8443/h?a=1", "https://example.com:8443/h"),
        ("http://[2001:db8::1]:8080/h?token=x", "http://[2001:db8::1]:8080/h"),
        ("https://example.com", "https://example.com"),
        ("https://user:pw@example.com/h?k=v", "https://example.com/h"),
        ("https://example.com:99999/h?k=v", ""),
    ],
)
def test_redact_health_url_keeps_only_scheme_host_port_and_path(url: str, redacted: str) -> None:
    assert redact_health_url(url) == redacted


async def test_the_body_is_read_only_up_to_the_cap() -> None:
    consumed = 0

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal consumed
            for _ in range(16):  # 1 MiB in 64 KiB chunks
                consumed += 1
                yield b"x" * 65_536

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Endless()))

    result = await probe(
        "https://taskflow.example.com/health",
        expected_status=200,
        timeout_ms=2000,
        allow_private=False,
        resolver=_resolving_to(PUBLIC),
        transport=transport,
    )

    assert result.outcome == "pass"
    assert consumed * 65_536 <= MAX_RESPONSE_BYTES + 65_536
    assert consumed < 16
