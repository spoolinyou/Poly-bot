"""Secret redaction, applied when anything is written to logs, the event table,
chat exports or an AI bundle. Tests fail if a secret pattern survives.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

REDACTED = "[REDACTED]"

# Field names whose values are always secret.
SECRET_KEYS = re.compile(
    r"(pass(word)?|secret|token|api[_-]?key|private[_-]?key|authorization|cookie|signature|"
    r"x-pm-signature|x-pm-access-key|totp|otp|seed|mnemonic|session|csrf|webhook)",
    re.IGNORECASE,
)

# Value patterns that look like credentials wherever they appear.
SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),                       # Anthropic
    re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}"),       # Stripe secret/restricted
    re.compile(r"\bwhsec_[A-Za-z0-9]{10,}"),                         # Stripe webhook secret
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),                     # AWS access key id
    re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*\S+"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                      # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-~+/]{16,}=*"),
    # PEM private keys; a block cut off before its END line (truncated logs) is redacted to the end
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*)"),
    re.compile(r"\b0x[a-fA-F0-9]{64}\b"),                             # raw 32-byte hex keys
    re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{86,88}={0,2}(?![A-Za-z0-9+/=])"),  # 64-byte base64 (Ed25519)
    re.compile(r"(?i)(password|passwd|secret|token|api_key)\s*[=:]\s*['\"]?[^\s'\",;]{6,}"),
]

# 12/24-word seed phrases (BIP-39 style): runs of lowercase words.
SEED_PHRASE = re.compile(r"\b(?:[a-z]{3,8}\s+){11,23}[a-z]{3,8}\b")


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Replace credential-looking substrings (and any known secret values) in text."""
    if not text:
        return text
    out = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, REDACTED)
    for pat in SECRET_PATTERNS:
        out = pat.sub(REDACTED, out)
    return out


def redact(obj: Any, extra_secrets: Iterable[str] = (), _depth: int = 0) -> Any:
    """Recursively redact a JSON-like structure. Keys that name a secret lose their value."""
    secrets = tuple(extra_secrets)
    if _depth > 20:
        return REDACTED
    if isinstance(obj, Mapping):
        clean: dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k)
            if SECRET_KEYS.search(key) and not isinstance(v, (bool, int, float)) and v not in (None, ""):
                clean[key] = REDACTED
            else:
                clean[key] = redact(v, secrets, _depth + 1)
        return clean
    if isinstance(obj, (list, tuple)):
        return [redact(v, secrets, _depth + 1) for v in obj]
    if isinstance(obj, str):
        return redact_text(obj, secrets)
    return obj


def contains_secret(text: str) -> bool:
    return redact_text(text) != text
