"""Secrets never survive into logs (hard rule)."""

from __future__ import annotations

import pytest

from ticklock import events
from ticklock.redact import REDACTED, contains_secret, redact, redact_text

FAKE_AWS_KEY_ID = "AKIA" + "ABCDEFGHIJKLMNOP"   # synthetic, built at runtime so scanners stay quiet

SAMPLES = [
    "sk-ant-" + "api03-" + "abcdefghijklmnopqrstuvwxyz0123456789",
    "sk_" + "live_51H" + "x" * 25 + "ABC",
    "whsec" + "_abcdefghijklmnop1234",
    FAKE_AWS_KEY_ID,
    "ghp" + "_abcdefghijklmnopqrstuvwxyz0123456789",
    "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
    "-----BEGIN " + "PRIVATE KEY-----\nMIIEv...\n-----END PRIVATE KEY-----",
    "0x" + "ab" * 32,
    "n" * 86 + "==",
]


@pytest.mark.parametrize("secret", SAMPLES)
@pytest.mark.hard_rule
def test_secret_patterns_are_redacted(secret):
    text = f"request failed with credentials {secret} at step 3"
    out = redact_text(text)
    assert secret not in out and REDACTED in out
    assert contains_secret(text)


@pytest.mark.hard_rule
def test_structured_fields_named_like_secrets_are_dropped():
    out = redact({"password": "hunter22", "nested": {"api_key": "abc123456", "ok": "fine"}, "count": 3})
    assert out["password"] == REDACTED and out["nested"]["api_key"] == REDACTED
    assert out["nested"]["ok"] == "fine" and out["count"] == 3


@pytest.mark.hard_rule
def test_events_redact_at_write_time():
    events.register_secret_values("SuperSecretVenueKey123")
    rec = events.build("SYSTEM", "ERROR", "failed using SuperSecretVenueKey123",
                       data={"token": "xyz12345678", "detail": FAKE_AWS_KEY_ID})
    blob = repr(rec.to_row())
    assert "SuperSecretVenueKey123" not in blob and FAKE_AWS_KEY_ID not in blob
    assert "xyz12345678" not in blob
    assert rec.label == "FAULT" and rec.code_location.startswith("backend/tests/")
