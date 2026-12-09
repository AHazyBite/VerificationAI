"""Field-level AES-256-GCM encryption for member IDs, subscriber IDs and DOBs.

The key is loaded from a root-only secrets file (FIELD_KEY_FILE), never from
the database or the repository. Stored format: "v1:" + base64(nonce | ciphertext).
"""
from __future__ import annotations

import base64
import os
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings

_PREFIX = "v1:"


@lru_cache
def _aes() -> AESGCM:
    return AESGCM(get_settings().resolved_field_key())


def reset_key_cache() -> None:
    _aes.cache_clear()


def encrypt_field(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    nonce = os.urandom(12)
    ct = _aes().encrypt(nonce, plaintext.encode("utf-8"), None)
    return _PREFIX + base64.b64encode(nonce + ct).decode("ascii")


def decrypt_field(stored: str | None) -> str | None:
    if stored is None:
        return None
    if not stored.startswith(_PREFIX):
        raise ValueError("encrypted field has an unknown format")
    blob = base64.b64decode(stored[len(_PREFIX):])
    return _aes().decrypt(blob[:12], blob[12:], None).decode("utf-8")


class EncryptedStr(TypeDecorator):
    """Column type: plaintext in Python, AES-GCM ciphertext in Postgres."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt_field(value)

    def process_result_value(self, value, dialect):
        return decrypt_field(value)
