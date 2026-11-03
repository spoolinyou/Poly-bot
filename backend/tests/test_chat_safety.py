"""Chat anti-scam checks: what is blocked, what is only flagged, what passes."""

from __future__ import annotations

import pytest

from ticklock.chat_safety import check, clean, regex_ok

SEED = "abandon ability able about above absent absorb abstract absurd abuse access accident"


@pytest.mark.parametrize("text", [
    SEED,
    "my key 0x" + "a1" * 32,
    "claim here https://po1ymarket-us.com/claim",
    "https://p0lymarket.app", "https://polyrnarket.com", "go to polymarkett.com now",
    "free money https://example.com/airdrop?x=1",
    "check https://bit.ly/abc", "https://xn--polymrket-xyz.com", "http://203.0.113.5/login",
])
def test_blocked(text: str) -> None:
    assert check(text).blocked, text


@pytest.mark.parametrize("text", ["dm me for help", "please send me your seed phrase to verify"])
def test_flagged_for_review(text: str) -> None:
    v = check(text)
    assert not v.blocked and "scam_phrase" in v.flags


@pytest.mark.parametrize("text", [
    "BTC looks strong into the 15m close, I think up wins this one",
    "reminder: staff will never ask for your seed phrase", "never share your seed phrase with anyone",
    "rules: https://docs.polymarket.us/ and https://polymarket.us/markets", "I like poly and market making",
])
def test_allowed(text: str) -> None:
    v = check(text)
    assert not v.blocked and not v.flags, (text, v)


def test_invisible_and_bidi_characters_are_removed() -> None:
    assert clean("hello​‮world") == "helloworld"


def test_moderator_filters_block_or_flag() -> None:
    custom = [("word", "pump group", "block"), ("domain", "sketchy.example", "flag")]
    assert check("join our pump group", custom).blocked
    assert "filter:domain" in check("see https://www.sketchy.example/x", custom).flags


def test_dangerous_regex_filters_are_rejected() -> None:
    assert regex_ok(r"free\s+usdc") and not regex_ok(r"(a+)+$") and not regex_ok("(")
