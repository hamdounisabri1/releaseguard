"""A local JWKS and token signer standing in for GitHub's OIDC provider (no network in tests)."""

import json
import time
from functools import lru_cache
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK, PyJWKSet
from jwt.algorithms import RSAAlgorithm
from jwt.exceptions import PyJWKClientError

from app.core.oidc import GITHUB_OIDC_ISSUER
from app.models import Application

KID = "test-key"


@lru_cache(maxsize=2)
def _private_key(name: str) -> rsa.RSAPrivateKey:
    del name  # one key per name, generated once per run (RSA generation is slow)
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class LocalKeys:
    """Implements ``app.core.oidc.SigningKeys`` over one in-memory RSA key."""

    def __init__(self) -> None:
        self.private = _private_key("github")
        jwk = json.loads(RSAAlgorithm.to_jwk(self.private.public_key()))
        jwk.update(kid=KID, alg="RS256", use="sig")
        self.jwks = PyJWKSet.from_dict({"keys": [jwk]})

    def get_signing_key_from_jwt(self, token: str) -> PyJWK:
        kid = jwt.get_unverified_header(token).get("kid")
        for key in self.jwks.keys:
            if key.key_id == kid:
                return key
        raise PyJWKClientError("Unable to find a signing key that matches the token")

    def sign(self, claims: dict[str, Any], *, kid: str = KID, other_key: bool = False) -> str:
        key = _private_key("attacker") if other_key else self.private
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


# --- GitHub Actions claims ------------------------------------------------------------------

AUDIENCE = "releaseguard-test"
SHA = "3f786850e387550fdab836ed7e6dc881de23001b"
RUN_ID = 4242


def ci_claims(application: Application, **overrides: Any) -> dict[str, Any]:
    """The claims GitHub puts in a CI token for ``application``'s ``ci.yml`` on ``main``.

    Any claim can be overridden or added; an override of ``None`` drops that claim.
    """
    now = int(time.time())
    repository = f"{application.repository_owner}/{application.repository_name}"
    claims: dict[str, Any] = {
        "iss": GITHUB_OIDC_ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "repository": repository,
        "repository_id": str(application.repository_id),  # GitHub sends ids as strings
        "workflow_ref": f"{repository}/.github/workflows/ci.yml@refs/heads/main",
        "ref": "refs/heads/main",
        "sha": SHA,
        "run_id": str(RUN_ID),
        "actor": "octocat",
        "event_name": "push",
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}
