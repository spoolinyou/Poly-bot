"""Regression (live server, 2026-11-09): the spoof filter kept every level of every market ever
seen in one flat dict and scanned all of it on each book message, so the Engine's CPU grew with
uptime until it hit 100% and the index feed went stale ~3,000 times a day."""

from __future__ import annotations

import dataclasses
import json
import time
from decimal import Decimal

from ticklock.engine.runner import Engine, MarketCall, MarketCtx
from ticklock.risk.engine import SpoofFilter
from ticklock.settings import Settings
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import Book, Level, parse_market
from ticklock.venue.rules import parse_rules


def _book(slug: str, at: int, shift: int = 0) -> Book:
    bids = [Level(Decimal(f"0.{40 - i - shift:02d}"), Decimal(10)) for i in range(5)]
    asks = [Level(Decimal(f"0.{60 + i + shift:02d}"), Decimal(10)) for i in range(5)]
    return Book(slug, bids, asks, "open", at, at, None)


def test_state_is_per_market_and_forget_drops_it() -> None:
    sf = SpoofFilter()
    sf.observe(_book("a", 0), 0)
    sf.observe(_book("b", 0), 0)
    sf.observe(_book("a", 100, shift=1), 100)       # a's levels moved within 100 ms → flagged
    assert sf.recently_spoofed("a") > 0 and sf.recently_spoofed("b") == 0
    before_b = dict(sf.seen["b"])
    sf.observe(_book("a", 200), 200)
    assert sf.seen["b"] == before_b                  # another market's message never touches b
    sf.forget("a")
    assert "a" not in sf.seen and "a" not in sf.flagged and sf.recently_spoofed("a") == 0


def test_cost_does_not_grow_with_markets_that_came_and_went() -> None:
    def per_msg_us(ended: int) -> float:
        sf = SpoofFilter()
        for i in range(ended):                       # ~6 days of ended windows, never forgotten
            sf.observe(_book(f"old-{i}", i), i)
        t0 = time.perf_counter()
        for k in range(500):
            sf.observe(_book("live", 10**6 + k, k % 3), 10**6 + k)
            sf.recently_spoofed("live")
        return (time.perf_counter() - t0) / 500 * 1e6
    small, big = per_msg_us(10), per_msg_us(10_000)
    assert big < small * 5 + 50, (small, big)        # was ~180x slower at 10k markets


async def test_engine_prune_forgets_spoof_state() -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    first = next(x for x in (parse_market(r) for r in raw) if x)
    mk = dataclasses.replace(first, window_end_ms=0)  # graded long ago → pruned on this tick
    ctx = MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug))
    ctx.graded = True
    eng.markets = {mk.slug: ctx}
    eng.spoof.observe(_book(mk.slug, 0), 0)
    eng.last_halt_logged[mk.slug] = "x"
    await eng._tick()
    assert mk.slug not in eng.markets and mk.slug not in eng.spoof.seen and mk.slug not in eng.last_halt_logged
    await eng.client.close()


def test_spoof_flag_is_recent_not_forever() -> None:
    """A market used to stay NO_TRADE_RISK for the rest of its window once 3 levels had ever been
    flagged (1,847 of 9,220 markets in a week). Flags now count only for SPOOF_RECENT_MS; within
    that time the flagged size is still ignored for sizing (hard rule)."""
    from ticklock import hard_rules
    sf = SpoofFilter()
    for k in range(3):                                       # three flickering levels
        sf.observe(_book("m", k * 300, shift=k), k * 300)
    t_flag = 900
    sf.observe(_book("m", t_flag), t_flag)
    assert sf.recently_spoofed("m", t_flag) >= 3
    soon = t_flag + 10_000
    flagged_level = next(iter(sf.flagged["m"]))
    probe = _book("m", soon)
    assert flagged_level not in {(s, lv.price) for s, lvs in (("bid", sf.aged(probe, soon).bids),
                                                               ("ask", sf.aged(probe, soon).asks)) for lv in lvs}
    later = t_flag + hard_rules.SPOOF_RECENT_MS + 1
    assert sf.recently_spoofed("m", later) == 0
    sf.observe(_book("m", later), later)
    assert not sf.flagged["m"]                               # expired flags are dropped, state stays small


def test_research_skips_our_recording_when_a_feed_was_degraded() -> None:
    from ticklock.research.dataset import degraded_slugs
    markets = [("ok", "btc", 1000, 1900), ("idx", "btc", 2000, 2900), ("venue", "eth", 3000, 3900),
               ("other-asset", "eth", 2000, 2900)]
    bad = {"index:btc": [2500], "venue:markets": [3100]}
    assert degraded_slugs(markets, bad) == {"idx", "venue"}
