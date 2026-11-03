"""Passwords, sessions, CSRF, TOTP and rate limits."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from datetime import UTC, datetime, timedelta

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ticklock.settings import get_settings

SESSION_COOKIE = "tl_session"
SESSION_DAYS = 14
ROLES = ("member", "moderator", "admin", "owner")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15

_hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    if not stored:
        _hasher.hash(password)    # keep timing similar for unknown users
        return False
    try:
        return _hasher.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problem(password: str, email: str = "") -> str | None:
    if len(password) < 10:
        return "Use at least 10 characters."
    if len(password) > 200:
        return "That password is too long."
    if email and email.split("@")[0].lower() in password.lower():
        return "Don't include your email name in the password."
    if password.lower() in {"password123", "qwertyuiop", "1234567890", "ticklock123", "letmein1234"}:
        return "That password is too common."
    return None


# ---------------------------------------------------------------- tokens
def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_expiry() -> datetime:
    return datetime.now(UTC) + timedelta(days=SESSION_DAYS)


def csrf_ok(session_csrf: str, header_value: str | None) -> bool:
    return bool(header_value) and hmac.compare_digest(session_csrf, header_value or "")


# ---------------------------------------------------------------- TOTP (secrets encrypted at rest)
def _key(purpose: bytes) -> bytes:
    secret = get_settings().session_secret.get_secret_value().encode()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"ticklock-v1", info=purpose).derive(secret)


def encrypt(plaintext: str, purpose: bytes = b"totp") -> str:
    nonce = os.urandom(12)
    ct = AESGCM(_key(purpose)).encrypt(nonce, plaintext.encode(), None)
    return base64.urlsafe_b64encode(nonce + ct).decode()


def decrypt(blob: str, purpose: bytes = b"totp") -> str:
    raw = base64.urlsafe_b64decode(blob.encode())
    return AESGCM(_key(purpose)).decrypt(raw[:12], raw[12:], None).decode()


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=get_settings().app_name)


def verify_totp(secret: str, code: str, last_step: int | None) -> int | None:
    """Return the accepted time step (for replay protection) or None."""
    code = "".join(ch for ch in code if ch.isdigit())
    if len(code) != 6:
        return None
    totp = pyotp.TOTP(secret)
    now = int(time.time())
    for drift in (0, -1, 1):
        step = now // 30 + drift
        if hmac.compare_digest(totp.at(step * 30), code):
            if last_step is not None and step <= last_step:
                return None        # code already used
            return step
    return None


def role_at_least(role: str, needed: str) -> bool:
    return ROLE_RANK.get(role, -1) >= ROLE_RANK[needed]
