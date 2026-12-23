"""Tokens (ES256), encryption at rest (AES-256-GCM), hashing of opaque secrets."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as pysecrets
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import secret

ISSUER = "hudu-tools"


def new_opaque(prefix: str) -> str:
    return f"{prefix}_{pysecrets.token_urlsafe(32)}"


def digest(value: str) -> bytes:
    """For high-entropy random tokens only."""
    return hashlib.sha256(value.encode()).digest()


def encrypt(plain: str, context: str) -> bytes:
    """`context` is authenticated: ciphertext copied to another row or column does not decrypt."""
    return seal(plain.encode(), _data_key(), context)


def decrypt(blob: bytes, context: str) -> str:
    return unseal(blob, _data_key(), context).decode()


def seal(plain: bytes, key: bytes, context: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, context.encode())


def unseal(blob: bytes, key: bytes, context: str) -> bytes:
    blob = bytes(blob)
    return AESGCM(key).decrypt(blob[:12], blob[12:], context.encode())


def object_key(kind: str, id: Any) -> bytes:
    """Key for what goes to Storage: one per connection for the IT Glue data, one per run for its logs. Workers get theirs with the job
    and never store them, so Storage holds nothing readable."""
    return hmac.digest(_data_key(), f"{kind}:{id}".encode(), "sha256")


def _data_key() -> bytes:
    key = base64.b64decode(secret("data_key"))
    if len(key) != 32:
        raise ValueError("data_key must be 32 bytes, base64 encoded")
    return key


def sign(audience: str, claims: dict[str, Any], ttl: int) -> str:
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": audience, "iat": now, "exp": now + ttl, **claims}, secret("jwt_private.pem"), algorithm="ES256")


def verify(token: str, audience: str) -> dict[str, Any]:
    return jwt.decode(token, secret("jwt_public.pem"), algorithms=["ES256"], audience=audience, issuer=ISSUER,
                      options={"require": ["exp", "iat", "sub", "aud", "iss"]})
