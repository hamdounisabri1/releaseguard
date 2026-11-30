"""Refuses every outbound network call a test makes, so a missing ``respx`` route fails the test
instead of reaching GitHub (testing.md: no real GitHub or AI calls in tests or CI).

Only loopback is allowed (the event loop's self-pipe, a local server). Postgres is unaffected:
psycopg connects through libpq, which never uses Python's ``socket`` module. ``respx`` answers
inside httpcore, before any socket exists, so mocked calls still work.
"""

import asyncio
import ipaddress
import socket
from typing import Any

import pytest

LOOPBACK_NAMES = frozenset({"localhost"})


class OutboundNetworkBlockedError(OSError):
    """A test tried to reach a host outside loopback: mock it with ``respx`` instead."""

    def __init__(self, host: object) -> None:
        super().__init__(f"outbound network blocked in tests: {host!r} (mock it with respx)")


def _is_local(host: object) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if not isinstance(host, str):
        return False
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _check(address: Any) -> None:
    if isinstance(address, (str, bytes)):  # AF_UNIX path
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_local(host):
        raise OutboundNetworkBlockedError(host)


def block_outbound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch name resolution and every connect path for the rest of the test."""
    real_getaddrinfo = socket.getaddrinfo
    real_create_connection = socket.create_connection
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        _check((host,))
        return real_getaddrinfo(host, *args, **kwargs)

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        _check(address)
        return real_create_connection(address, *args, **kwargs)

    def connect(self: socket.socket, address: Any) -> None:
        _check(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check(address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)

    # asyncio skips getaddrinfo for an IP literal, and the Windows proactor connects through
    # ConnectEx rather than socket.connect: guard the loops' own connect too.
    loops: list[type[Any]] = [asyncio.selector_events.BaseSelectorEventLoop]
    if hasattr(asyncio, "proactor_events"):
        loops.append(asyncio.proactor_events.BaseProactorEventLoop)
    for loop in loops:
        real_sock_connect = loop.sock_connect

        async def sock_connect(
            self: Any, sock: socket.socket, address: Any, _real: Any = real_sock_connect
        ) -> None:
            _check(address)
            await _real(self, sock, address)

        monkeypatch.setattr(loop, "sock_connect", sock_connect)
