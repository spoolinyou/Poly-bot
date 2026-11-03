"""Venue client basics: signing, payload parsing, rules recognition, fees."""

from __future__ import annotations

import base64
from decimal import Decimal

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ticklock.venue.auth import VenueSigner
from ticklock.venue.fees import exact_fee, order_fee_bound, round_fee
from ticklock.venue.models import parse_book, parse_index_series, parse_market
from ticklock.venue.rules import RuleStatus, parse_rules

# RFC 8032 test vector 1 (Ed25519)
RFC_SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
RFC_PUB = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")


def test_signer_matches_ed25519_and_doc_message_format():
    signer = VenueSigner("key-id", base64.b64encode(RFC_SEED + RFC_PUB).decode())  # 64-byte form
    h = signer.headers("get", "/v1/account/balances", ts_ms=1700000000000)
    assert h["X-PM-Access-Key"] == "key-id" and h["X-PM-Timestamp"] == "1700000000000"
    pub = Ed25519PublicKey.from_public_bytes(RFC_PUB)
    pub.verify(base64.b64decode(h["X-PM-Signature"]), b"1700000000000GET/v1/account/balances")


def test_signer_refuses_query_strings_and_hides_key():
    signer = VenueSigner("k", base64.b64encode(RFC_SEED).decode())
    with pytest.raises(ValueError):
        signer.headers("GET", "/v1/portfolio/activities?limit=5")
    assert "redacted" in repr(signer)


def test_parse_live_updown_markets(venue_fixture):
    markets = [parse_market(m) for m in venue_fixture("markets_crypto_open.json")["markets"]]
    updown = [m for m in markets if m]
    assert len(updown) >= 12
    assets = {m.asset for m in updown}
    assert {"btc", "eth", "sol", "xrp"} <= assets
    assert {m.horizon for m in updown} >= {"5m", "15m", "1h"}
    for m in updown:
        assert m.window_end_ms > m.window_start_ms
        assert m.fee_coefficient == Decimal("0.0695")
        assert m.tick_size == Decimal("0.01")


def test_every_live_market_rule_is_recognized(venue_fixture):
    for raw in venue_fixture("markets_crypto_open.json")["markets"] + \
            venue_fixture("markets_crypto_closed_updown.json")["markets"]:
        m = parse_market(raw)
        if m is None:
            continue
        spec = parse_rules(m)
        assert spec.status is RuleStatus.RECOGNIZED, (m.slug, spec.reason)
        assert spec.index_symbol == m.index_symbol
        assert spec.decimals == m.price_decimals
        assert spec.tie_goes_up


def test_changed_rule_text_is_not_tradeable(venue_fixture):
    raw = dict(venue_fixture("markets_crypto_open.json")["markets"][0])
    raw = next(m for m in venue_fixture("markets_crypto_open.json")["markets"] if parse_market(m))
    altered = dict(raw, description=raw["description"].replace("greater than or equal to", "greater than"))
    spec = parse_rules(parse_market(altered))
    assert spec.status is RuleStatus.UNKNOWN and not spec.tradeable
    terms = dict(raw["assetPriceTerms"], priceDecimals=7)
    spec2 = parse_rules(parse_market(dict(raw, assetPriceTerms=terms)))
    assert spec2.status is RuleStatus.MISMATCH


def test_closed_market_outcomes(venue_fixture):
    for raw in venue_fixture("markets_crypto_closed_updown.json")["markets"]:
        m = parse_market(raw)
        assert m and m.is_resolved
        assert m.outcome() == ("UP" if m.settlement_price >= m.price_to_beat else "DOWN")


def test_book_and_index_parsing(venue_fixture):
    book = parse_book(venue_fixture("market_book.json"), local_ms=0)
    assert book.bids == sorted(book.bids, key=lambda lv: lv.price, reverse=True)
    assert book.asks == sorted(book.asks, key=lambda lv: lv.price)
    if book.best_bid and book.best_ask:
        assert book.best_bid < book.best_ask and not book.crossed
    series = parse_index_series(venue_fixture("asset_prices_1s.json"))
    assert set(series) == {"btc", "eth", "sol", "xrp"}
    assert all(p.tick_count > 0 for pts in series.values() for p in pts)


def test_fee_formula_matches_published_schedule():
    theta = Decimal("0.0695")
    # docs.polymarket.us/fees: 100-lot at $0.50 → taker pays $1.74; at $0.97 → $0.20
    assert round_fee(exact_fee(Decimal(100), Decimal("0.50"), theta)) == Decimal("1.74")
    assert round_fee(exact_fee(Decimal(100), Decimal("0.97"), theta)) == Decimal("0.20")
    # Example 1: 1,000 at $0.10 → $6.26
    assert round_fee(exact_fee(Decimal(1000), Decimal("0.10"), theta)) == Decimal("6.26")
    # buying NO at q is selling YES at 1−q: same fee
    assert exact_fee(Decimal(10), Decimal("0.3"), theta) == exact_fee(Decimal(10), Decimal("0.7"), theta)
    # multi-fill bound = banker's rounding of the cumulative exact fee
    fills = [(Decimal("0.50"), Decimal(60)), (Decimal("0.51"), Decimal(40))]
    assert order_fee_bound(fills, theta) == round_fee(
        exact_fee(Decimal(60), Decimal("0.50"), theta) + exact_fee(Decimal(40), Decimal("0.51"), theta))
