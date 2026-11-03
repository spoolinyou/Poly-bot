"""Request signing for the Polymarket US Retail API.

Verified 2026-11-02 against docs.polymarket.us/api-reference/authentication and the
official SDK (github.com/Polymarket/polymarket-us-python, polymarket_us/auth.py):

    message   = f"{timestamp_ms}{METHOD}{path}"      # path excludes the query string
    signature = base64(Ed25519.sign(message))        # key = first 32 bytes of the base64 secret
    headers   = X-PM-Access-Key, X-PM-Timestamp, X-PM-Signature

Timestamps must be within 30 s of server time.
"""

from __future__ import annotations

import base64
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class VenueSigner:
    """Holds the key in memory only; never logs or serialises it."""

    __slots__ = ("_key", "_key_id")

    def __init__(self, key_id: str, secret_b64: str) -> None:
        raw = base64.b64decode(secret_b64)
        if len(raw) < 32:
            raise ValueError("secret key is too short to be an Ed25519 key")
        self._key = Ed25519PrivateKey.from_private_bytes(raw[:32])
        self._key_id = key_id

    def headers(self, method: str, path: str, ts_ms: int | None = None) -> dict[str, str]:
        if "?" in path:
            raise ValueError("sign the path without the query string")
        ts = str(ts_ms if ts_ms is not None else int(time.time() * 1000))
        sig = self._key.sign(f"{ts}{method.upper()}{path}".encode())
        return {
            "X-PM-Access-Key": self._key_id,
            "X-PM-Timestamp": ts,
            "X-PM-Signature": base64.b64encode(sig).decode(),
        }

    def __repr__(self) -> str:  # never reveal key material
        return "VenueSigner(<redacted>)"
