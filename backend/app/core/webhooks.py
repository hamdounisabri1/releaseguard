"""GitHub webhook signatures (``X-Hub-Signature-256``): HMAC-SHA256 of the raw body, compared in
constant time, checked **before** the body is parsed (security.md).
"""

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def signature_matches(secret: bytes, body: bytes, header: str | None) -> bool:
    """Whether ``header`` is ``sha256=<hex HMAC of body>`` under ``secret``."""
    if not secret or not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = SIGNATURE_PREFIX + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode("utf-8", "replace"))
