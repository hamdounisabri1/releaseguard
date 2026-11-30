"""The test harness itself (SCRUM-52): no test can reach the network, GitHub is mocked with
``respx``, and OIDC tokens with any claims are signed by a local JWKS.
"""

import socket
import urllib.error
import urllib.request
import uuid

import httpx
import pytest
import respx
from jwt.exceptions import PyJWKClientConnectionError

from app.core.oidc import OidcVerifier
from app.models import Application
from tests.github_fakes import API
from tests.network_guard import OutboundNetworkBlockedError
from tests.oidc_keys import AUDIENCE, LocalKeys, ci_claims


def _application() -> Application:
    return Application(
        repository_owner="octo-org", repository_name="taskflow", repository_id=123456
    )


# --- No outbound network ------------------------------------------------------------------


async def test_an_unmocked_github_call_fails_the_test() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(httpx.ConnectError, match="outbound network blocked"):
            await client.get(f"{API}/repos/octo/repo")


def test_a_sync_http_call_to_an_ip_literal_fails_too() -> None:
    with httpx.Client() as client, pytest.raises(httpx.ConnectError, match="blocked"):
        client.get("https://140.82.112.6/")


def test_urllib_cannot_reach_out_either() -> None:
    with pytest.raises(urllib.error.URLError) as caught:
        urllib.request.urlopen("https://example.com/", timeout=1)
    assert isinstance(caught.value.reason, OutboundNetworkBlockedError)


def test_the_real_oidc_verifier_cannot_fetch_githubs_jwks() -> None:
    verifier = OidcVerifier.for_github(AUDIENCE)
    token = LocalKeys().sign(ci_claims(_application()))

    with pytest.raises(PyJWKClientConnectionError):
        verifier.keys.get_signing_key_from_jwt(token)


def test_loopback_is_still_allowed() -> None:
    assert socket.getaddrinfo("127.0.0.1", 5432)
    assert socket.getaddrinfo("localhost", 5432)
    with pytest.raises(OutboundNetworkBlockedError):
        socket.getaddrinfo("api.github.com", 443)


# --- respx ----------------------------------------------------------------------------------


async def test_a_mocked_route_answers(gh: respx.MockRouter) -> None:
    route = gh.get("/repos/octo/repo").mock(return_value=httpx.Response(200, json={"id": 1}))

    async with httpx.AsyncClient() as client:
        response = await client.get(f"{API}/repos/octo/repo")

    assert response.json() == {"id": 1}
    assert route.call_count == 1


async def test_a_request_no_route_matches_is_refused(gh: respx.MockRouter) -> None:
    gh.get("/repos/octo/repo").mock(return_value=httpx.Response(200))

    async with httpx.AsyncClient() as client:
        with pytest.raises(respx.models.AllMockedAssertionError):
            await client.get(f"{API}/repos/octo/other")


# --- OIDC tokens with any claims ----------------------------------------------------------


def test_a_minted_token_carries_any_claims_and_verifies() -> None:
    keys = LocalKeys()
    nonce = str(uuid.uuid4())
    token = keys.sign(ci_claims(_application(), job_workflow_ref="custom", nonce=nonce))

    claims = OidcVerifier(AUDIENCE, keys).verify(token)

    assert claims.repository_id == 123456
    assert claims.sha == ci_claims(_application())["sha"]


def test_an_override_of_none_drops_the_claim() -> None:
    claims = ci_claims(_application(), ref=None, exp=None, extra="x")

    assert "ref" not in claims and "exp" not in claims
    assert claims["extra"] == "x"
