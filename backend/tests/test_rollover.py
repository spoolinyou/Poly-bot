"""The live view rolls from one window to the next without a gap (DECISIONS D37).

Before: the Engine learned about a window only once the venue listed it as open and the next
20-second discovery poll ran — 20–45 s into the window — and the grid dropped the old card 5 s
after its close. Now the next window is loaded ~3 minutes ahead, the grid shows one card per coin
and window length that switches at the open, and the signal feed keeps its entries.
"""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal
from typing import Any

import pytest

from ticklock.engine import runner
from ticklock.engine.runner import Engine, MarketCall, MarketCtx
from ticklock.settings import Settings
from ticklock.signals.engine import State
from ticklock.timeutil import now_ms
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import parse_market
from ticklock.venue.rules import parse_rules


class Bus:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any, str]] = []

    async def publish(self, channel: str, payload: Any, key: str = "", ttl_s: int = 0) -> None:
        self.sent.append((channel, payload, key))

    async def append_series(self, pts: dict[str, Any]) -> None:
        return None


def _template() -> Any:
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    return next(mk for mk in (parse_market(m) for m in raw) if mk and mk.horizon == "5m")


def _mk(start_ms: int, status: str = "MARKET_STATUS_OPEN", asset: str = "btc") -> Any:
    t = _template()
    return dataclasses.replace(t, slug=f"{asset}-5m-{start_ms}", asset=asset, window_start_ms=start_ms,
                               window_end_ms=start_ms + 300_000, status=status, settlement_price=None)


def _ctx(mk: Any) -> MarketCtx:
    return MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug))


@pytest.fixture
async def eng():  # type: ignore[no-untyped-def]
    e = Engine(Settings(VENUE_MODE="fixtures"))
    e.bus = Bus()  # type: ignore[assignment]
    yield e
    await e.client.close()


async def test_one_card_per_slot_switches_at_the_open_and_says_how_the_last_window_ended(eng: Engine) -> None:
    t0 = (now_ms() // 300_000) * 300_000
    prev, cur, nxt = _ctx(_mk(t0 - 300_000)), _ctx(_mk(t0)), _ctx(_mk(t0 + 300_000, "MARKET_STATUS_CLOSED"))
    prev.graded, prev.result = True, "WIN"
    prev.call.side, prev.call.call_state = "UP", State.LOCKED
    eng.markets = {c.slug: c for c in (prev, cur, nxt)}
    rows = eng._slot_rows(t0 + 10_000)
    assert [r["slug"] for r in rows] == [cur.slug]                    # one card, the open window
    assert rows[0]["previous"]["slug"] == prev.slug and rows[0]["previous"]["result"] == "WIN"
    assert rows[0]["previous"]["side"] == "UP"
    # one millisecond after the close the same card is already the next window
    rows = eng._slot_rows(t0 + 300_000)
    assert [r["slug"] for r in rows] == [nxt.slug]
    assert rows[0]["previous"]["slug"] == cur.slug and rows[0]["previous"]["result"] is None   # settling
    # between windows (none open), the card shows the next one
    del eng.markets[cur.slug]
    rows = eng._slot_rows(t0 + 200_000)
    assert [r["slug"] for r in rows] == [nxt.slug] and rows[0]["previous"]["slug"] == prev.slug
    # the next window is not known (discovery failed): the ended one stays a minute rather than vanish
    del eng.markets[nxt.slug]
    eng.markets[cur.slug] = cur
    assert [r["slug"] for r in eng._slot_rows(t0 + 330_000)] == [cur.slug]
    assert eng._slot_rows(t0 + 361_000) == []


async def test_each_coin_and_window_length_has_its_own_card(eng: Engine) -> None:
    t0 = (now_ms() // 300_000) * 300_000
    a, b = _ctx(_mk(t0, asset="btc")), _ctx(_mk(t0, asset="eth"))
    eng.markets = {c.slug: c for c in (a, b)}
    assert sorted(r["asset"] for r in eng._slot_rows(t0 + 1000)) == ["btc", "eth"]


async def test_a_window_the_venue_has_not_opened_is_never_traded(eng: Engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    t0 = now_ms()
    ctx = _ctx(_mk(t0 - 1000, "MARKET_STATUS_CLOSED"))
    ctx.book, ctx.fv = object(), object()  # type: ignore[assignment]
    entered: list[str] = []
    monkeypatch.setattr(runner, "may_enter", lambda sig: True)
    monkeypatch.setattr(runner, "specs_for", lambda rt: entered.append("asked") or [])

    class Sig:
        side = "UP"
    await eng._maybe_trade(ctx, Sig(), t0)  # type: ignore[arg-type]
    assert entered == []                                  # stopped before any strategy was asked
    ctx.market = dataclasses.replace(ctx.market, status="MARKET_STATUS_OPEN")
    await eng._maybe_trade(ctx, Sig(), t0)  # type: ignore[arg-type]
    assert entered == ["asked"]


async def test_discovery_loads_the_next_windows_before_they_open(eng: Engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    t0 = now_ms() - 100_000
    open_now, soon = _mk(t0), _mk(now_ms() + 60_000, "MARKET_STATUS_CLOSED")      # opens in a minute
    asked: dict[str, Any] = {}

    async def listed(closed: bool = False, end_date_min: str | None = None, max_pages: int = 40,
                     end_date_max: str | None = None) -> list[Any]:
        if closed:
            asked.update(lo=end_date_min, hi=end_date_max)
            return [soon, _mk(now_ms() + 3_600_000, "MARKET_STATUS_CLOSED")]   # an hour away: not yet
        return [open_now]
    monkeypatch.setattr(eng.client, "list_updown_markets", listed)

    async def nothing(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(runner, "upsert_market", nothing)
    monkeypatch.setattr(eng, "_settle_closed", nothing)
    eng.runtime.coins = "all"  # type: ignore[assignment]
    await eng._discover()
    assert set(eng.markets) == {open_now.slug, soon.slug}
    assert soon.slug in eng.venue_feed.slugs                      # its book streams before the open
    assert asked["lo"] and asked["hi"] and asked["lo"] < asked["hi"]


async def test_an_opened_window_is_checked_directly_until_the_venue_says_open(eng: Engine, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    t0 = now_ms()
    ctx = _ctx(_mk(t0 - 500, "MARKET_STATUS_CLOSED"))
    eng.markets = {ctx.slug: ctx}
    calls: list[str] = []

    async def get_market(slug: str) -> Any:
        calls.append(slug)
        return dataclasses.replace(ctx.market, status="MARKET_STATUS_OPEN", price_to_beat=Decimal("70000"))
    monkeypatch.setattr(eng.client, "get_market", get_market)
    await eng._refresh_opening()
    assert calls == [ctx.slug] and ctx.market.status == "MARKET_STATUS_OPEN"
    await eng._refresh_opening()
    assert calls == [ctx.slug]                                    # open now: no more checks


async def test_the_signal_feed_keeps_its_newest_entries_for_a_page_load(eng: Engine) -> None:
    for i in range(45):
        await eng._feed_signal({"slug": f"m{i}", "state": "CALLED"})
    bus: Bus = eng.bus  # type: ignore[assignment]
    kept = [p for ch, p, key in bus.sent if ch == "signals"][-1]
    assert len(kept) == 40 and kept[0]["slug"] == "m44" and "at" in kept[0]
    assert [k for ch, _, k in bus.sent if ch == "signals"][-1] == runner.KEY_SIGNALS
