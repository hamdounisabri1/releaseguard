"""AES-256-GCM for the encrypted instance settings (ADR-0009, SCRUM-128).

One 12-byte random nonce per write, and the setting's name is the associated data, so a
ciphertext copied under another name fails to decrypt. A sealed value is tagged with the
``key_id`` of the key that made it, which is how a rotation finds rows still under the previous key.

Errors carry a fixed message: never a value, a key or the cryptography library's own text.
"""

import hashlib
import os
from dataclasses import dataclass
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


class SecretsKeyError(RuntimeError):
    """Stored settings can't be read with the configured key(s). ``reason`` is ``missing`` or
    ``wrong``; the message names how many rows and the variables, nothing else.
    """

    def __init__(self, reason: Literal["missing", "wrong"], count: int) -> None:
        self.reason = reason
        self.count = count
        if reason == "missing":
            message = (
                f"{count} instance settings are stored encrypted but "
                "SECRETS_ENCRYPTION_KEY is not set"
            )
        else:
            message = (
                f"{count} instance settings can't be decrypted with "
                "SECRETS_ENCRYPTION_KEY or SECRETS_ENCRYPTION_KEY_PREVIOUS"
            )
        super().__init__(message)


@dataclass(frozen=True)
class Sealed:
    key_id: str
    nonce: bytes
    ciphertext: bytes


def key_id(key: bytes) -> str:
    """The first 8 bytes of the key's SHA-256, as hex: names a key without revealing it."""
    return hashlib.sha256(key).digest()[:8].hex()


class SecretBox:
    def __init__(self, current: bytes | None, previous: bytes | None = None) -> None:
        self._keys: dict[str, bytes] = {}
        for key in (previous, current):
            if key is not None:
                self._keys[key_id(key)] = key
        self._current_id = key_id(current) if current is not None else None

    @property
    def can_encrypt(self) -> bool:
        return self._current_id is not None

    @property
    def current_key_id(self) -> str | None:
        return self._current_id

    def encrypt(self, name: str, plaintext: str) -> Sealed:
        if self._current_id is None:
            raise SecretsKeyError("missing", 1)
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = AESGCM(self._keys[self._current_id]).encrypt(
            nonce, plaintext.encode("utf-8"), name.encode("utf-8")
        )
        return Sealed(self._current_id, nonce, ciphertext)

    def decrypt(self, name: str, sealed: Sealed) -> str:
        key = self._keys.get(sealed.key_id)
        if key is None:
            raise SecretsKeyError("wrong", 1) from None
        try:
            plain = AESGCM(key).decrypt(sealed.nonce, sealed.ciphertext, name.encode("utf-8"))
            return plain.decode("utf-8")
        except (InvalidTag, ValueError):
            raise SecretsKeyError("wrong", 1) from None
