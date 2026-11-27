"""Gemini's best bid / ask, kept up to date per change (D55): always equal to scanning the book."""

from __future__ import annotations

import random
from decimal import Decimal

from ticklock.feeds.spot import Gemini, SpotQuote


def _msg(changes: list[list[str]]) -> dict:
    return {"type": "l2_updates", "symbol": "BTCUSD", "changes": changes}


def test_incremental_best_equals_a_full_scan_after_every_message() -> None:
    rng = random.Random(7)
    g = Gemini(["btc"])
    g.subscribe()
    snap = [["buy", f"{100 - i / 100:.2f}", "1"] for i in range(1, 200)] + \
           [["sell", f"{100 + i / 100:.2f}", "1"] for i in range(1, 200)]
    g.parse(_msg(snap), 0)
    for _ in range(5000):
        changes = []
        for _ in range(rng.randint(1, 4)):
            side = rng.choice(["buy", "sell"])
            px = 100 - rng.randint(1, 30) / 100 if side == "buy" else 100 + rng.randint(1, 30) / 100
            changes.append([side, f"{px:.2f}", "0" if rng.random() < 0.5 else f"{rng.random():.4f}"])
        q = next(e for e in g.parse(_msg(changes), 0) if isinstance(e, SpotQuote))
        book = g.books["btc"]
        assert q.bid == (max(book["buy"]) if book["buy"] else None)
        assert q.ask == (min(book["sell"]) if book["sell"] else None)


def test_a_reconnect_starts_from_the_new_snapshot_only() -> None:
    g = Gemini(["btc"])
    g.subscribe()
    g.parse(_msg([["buy", "101.00", "1"], ["sell", "102.00", "1"]]), 0)
    g.subscribe()                                         # reconnected: the 101 bid is gone at the venue
    q = g.parse(_msg([["buy", "99.00", "1"], ["sell", "100.00", "1"]]), 0)[0]
    assert isinstance(q, SpotQuote) and q.bid == Decimal("99.00") and q.ask == Decimal("100.00")
