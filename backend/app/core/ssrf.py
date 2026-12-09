"""SSRF guard for health URLs (guide §13.4, ``security.md``), shared by the API and the worker.

Two moments, one function (``check_health_url``):

* **On save** (the API, which makes no outbound calls): ``resolver=None``, so only the static
  parts are checked (scheme, userinfo, host, port, ``localhost``, a literal IP). No DNS.
* **Before every request** (the worker, ``probe``): the host is resolved, **every** address must
  be allowed, and the request goes to the checked address itself (pinned), so DNS can't change
  between the check and the connection. Redirects are never followed and the body is capped.

Failures carry a **reason code** only, never the URL or an exception message: both end up in
logs, audit entries and ``health_checks.error_message``, and a URL may hold credentials.
"""

import asyncio
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import SplitResult, urlsplit

import httpx

MAX_RESPONSE_BYTES = 65_536
MAX_URL_LENGTH = 2048

Resolver = Callable[[str, int], list[str]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# inet_aton also reads `2130706433`, `0x7f.1` or `017700000001` as an IPv4 address, which
# `ipaddress` doesn't. A name that looks like one is refused rather than left to the resolver.
_NUMERIC_HOST = re.compile(r"(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+))*")
# IPv6 ranges that carry an IPv4 address inside (NAT64, 6to4): refused, they could reach a
# private IPv4 network while looking global.
_EMBEDDED_V4 = tuple(
    ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")
)
# The only IPv6 space handed out as global unicast. `is_global` alone also accepts deprecated
# ranges such as IPv4-compatible `::/96` (`::7f00:1` is 127.0.0.1) and site-local `fec0::/10`,
# so a public IPv6 address must be in here too: deny by default.
_GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")
_DEFAULT_PORTS = {"http": 80, "https": 443}


class HealthUrlRefusedError(Exception):
    """The URL (or an address it resolves to) is not allowed. ``reason`` is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class HealthTarget:
    url: str
    scheme: str
    host: str
    port: int
    path_qs: str
    address: str | None  # the checked IP to connect to; None when the host wasn't resolved


@dataclass(frozen=True)
class ProbeResult:
    outcome: Literal["pass", "fail", "blocked"]
    http_status: int | None = None
    response_time_ms: int | None = None
    error: str | None = None  # a reason code, never an exception message or the URL


def redact_health_url(url: str) -> str:
    """``scheme://host[:port]/path`` without userinfo, query string or fragment.

    For audit entries: the query string can hold a token, and ``audit_logs`` is append-only.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{parts.path}"


def system_resolver(host: str, port: int) -> list[str]:
    """Every address of ``host`` (blocking: call it through ``asyncio.to_thread``)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _address_allowed(address: IPAddress, *, allow_private: bool) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif any(address in network for network in _EMBEDDED_V4):
            return False
    if address.is_multicast or address.is_unspecified:
        return False
    if address.is_global and (
        isinstance(address, ipaddress.IPv4Address) or address in _GLOBAL_UNICAST_V6
    ):
        return True
    return allow_private and (address.is_private or address.is_loopback or address.is_link_local)


def _parse(url: str) -> tuple[SplitResult, str, int]:
    if not url or len(url) > MAX_URL_LENGTH or not url.isascii() or not url.isprintable():
        raise HealthUrlRefusedError("invalid_url")
    if any(char.isspace() for char in url):
        raise HealthUrlRefusedError("invalid_url")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise HealthUrlRefusedError("invalid_url") from None
    if parts.scheme not in _DEFAULT_PORTS:
        raise HealthUrlRefusedError("scheme_not_allowed")
    if "@" in parts.netloc:
        raise HealthUrlRefusedError("userinfo_not_allowed")
    if not host:
        raise HealthUrlRefusedError("no_host")
    if "%" in host:  # an IPv6 zone id
        raise HealthUrlRefusedError("invalid_url")
    if port == 0:
        raise HealthUrlRefusedError("invalid_port")
    return parts, host.rstrip("."), port or _DEFAULT_PORTS[parts.scheme]


def _literal_ip(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def check_health_url(
    url: str, *, allow_private: bool, resolver: Resolver | None = None
) -> HealthTarget:
    """Return the checked target, or raise ``HealthUrlRefusedError(reason)``.

    Without ``resolver`` nothing is resolved (the API's save-time check). With one, **every**
    address the host resolves to must be allowed, and the first becomes ``address``.
    """
    parts, host, port = _parse(url)
    if not host:
        raise HealthUrlRefusedError("no_host")
    path_qs = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    literal = _literal_ip(host)
    address: str | None = None
    if literal is not None:
        if not _address_allowed(literal, allow_private=allow_private):
            raise HealthUrlRefusedError("address_not_allowed")
        address = str(literal)
    else:
        if not allow_private and (host == "localhost" or host.endswith(".localhost")):
            raise HealthUrlRefusedError("address_not_allowed")
        if _NUMERIC_HOST.fullmatch(host):
            raise HealthUrlRefusedError("invalid_host")
        if resolver is not None:
            address = _resolve(host, port, resolver, allow_private=allow_private)
    return HealthTarget(
        url=url, scheme=parts.scheme, host=host, port=port, path_qs=path_qs, address=address
    )


def _resolve(host: str, port: int, resolver: Resolver, *, allow_private: bool) -> str:
    try:
        raw = resolver(host, port)
    except (OSError, UnicodeError):  # socket.gaierror is an OSError
        raise HealthUrlRefusedError("unresolvable") from None
    if not raw:
        raise HealthUrlRefusedError("unresolvable")
    addresses: list[IPAddress] = []
    for item in raw:
        parsed = _literal_ip(item)
        if parsed is None:
            raise HealthUrlRefusedError("address_not_allowed")
        addresses.append(parsed)
    if not all(_address_allowed(a, allow_private=allow_private) for a in addresses):
        raise HealthUrlRefusedError("address_not_allowed")
    return str(addresses[0])


def _pinned_url(target: HealthTarget, address: str) -> str:
    ip = ipaddress.ip_address(address)
    netloc = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"{target.scheme}://{netloc}:{target.port}{target.path_qs}"


def _host_header(target: HealthTarget) -> str:
    host = f"[{target.host}]" if ":" in target.host else target.host
    if target.port == _DEFAULT_PORTS[target.scheme]:
        return host
    return f"{host}:{target.port}"


async def probe(
    url: str,
    *,
    expected_status: int,
    timeout_ms: int,
    allow_private: bool,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ProbeResult:
    """One health request: guard (resolve, check every address) then GET the pinned address.

    A refused URL gives ``blocked`` and no request. A redirect is never followed: a 3xx that
    isn't the expected status fails with ``redirect_refused``. Reads at most
    ``MAX_RESPONSE_BYTES`` of the body. ``error`` is always a reason code.
    """
    timeout = timeout_ms / 1000
    try:
        # The lookup is bounded by the same timeout as the request (a thread can't be
        # cancelled, but the check stops waiting for it).
        async with asyncio.timeout(timeout):
            target = await asyncio.to_thread(
                check_health_url, url, allow_private=allow_private, resolver=resolver
            )
    except HealthUrlRefusedError as refused:
        return ProbeResult("blocked", error=refused.reason)
    except TimeoutError:
        return ProbeResult("blocked", error="unresolvable")
    if target.address is None:  # a resolver was given, so this can't happen
        return ProbeResult("blocked", error="unresolvable")

    extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            async with (
                httpx.AsyncClient(
                    follow_redirects=False,
                    trust_env=False,
                    timeout=timeout,
                    transport=transport,
                    headers={
                        "Accept-Encoding": "identity",
                        "User-Agent": "ReleaseGuard-HealthCheck",
                    },
                ) as client,
                client.stream(
                    "GET",
                    _pinned_url(target, target.address),
                    headers={"Host": _host_header(target)},
                    extensions=extensions,
                ) as response,
            ):
                read = 0
                async for chunk in response.aiter_raw():
                    read += len(chunk)
                    if read >= MAX_RESPONSE_BYTES:
                        break
                status = response.status_code
    except (TimeoutError, httpx.TimeoutException):
        return ProbeResult("fail", error="timeout")
    except httpx.HTTPError:
        return ProbeResult("fail", error="connection_error")
    elapsed = int((time.monotonic() - started) * 1000)
    if not 100 <= status <= 599:  # h11 accepts any three digits; health_checks only stores these
        return ProbeResult("fail", None, elapsed, "invalid_status")
    if status == expected_status:
        return ProbeResult("pass", status, elapsed)
    reason = "redirect_refused" if 300 <= status < 400 else "unexpected_status"
    return ProbeResult("fail", status, elapsed, reason)
