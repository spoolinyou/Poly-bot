"""Regression: Engine._publish must survive discovery adding markets while it awaits the bus
(live server, 2026-11-03: 'RuntimeError: dictionary changed size during iteration', 8× in 24 h)."""

from __future__ import annotations

import json
from typing import Any

from ticklock.engine.runner import Engine, MarketCall, MarketCtx
from ticklock.settings import Settings
from ticklock.timeutil import now_ms
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import parse_book, parse_market
from ticklock.venue.rules import parse_rules


class GrowingBus:
    """Adds a market to the Engine on every per-market publish, like a discovery run would."""

    def __init__(self, engine: Engine, spare: list[MarketCtx]) -> None:
        self.engine, self.spare, self.published = engine, spare, 0

    async def publish(self, channel: str, payload: Any, key: str = "", ttl_s: int = 0) -> None:
        self.published += 1
        if channel == "market" and self.spare:
            ctx = self.spare.pop()
            self.engine.markets[ctx.slug] = ctx

    async def append_series(self, pts: dict[str, Any]) -> None:
        return None


def _ctxs() -> list[MarketCtx]:
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    book = parse_book(json.loads((DEFAULT_DIR / "market_book.json").read_text()), now_ms())
    out = []
    for m in raw:
        mk = parse_market(m)
        if mk:
            out.append(MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug), book=book))
    return out


async def test_publish_survives_markets_added_mid_loop() -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    ctxs = _ctxs()
    assert len(ctxs) >= 3
    first, *rest = ctxs
    eng.markets = {first.slug: first}
    eng.bus = GrowingBus(eng, rest)  # type: ignore[assignment]
    await eng._publish()
    assert len(eng.markets) >= 2
    await eng.client.close()


async def test_task_failure_event_says_where_it_failed(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A one-off crash must be diagnosable after the container is gone (2026-11-09 _publish)."""
    from ticklock import events
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    seen: list[dict] = []

    async def capture(category: str, severity: str, summary: str, **kw):  # type: ignore[no-untyped-def]
        seen.append({"summary": summary, **kw})
    monkeypatch.setattr(events, "emit", capture)

    async def boom() -> None:
        eng.stop()
        {}.pop("missing")
    await eng._loop(boom, 0.01)
    assert seen and seen[0]["summary"] == "Engine task boom failed"
    assert any("test_engine_publish.py" in f and "boom" in f for f in seen[0]["data"]["where"])
    await eng.client.close()


def test_chart_series_carries_the_algos_p_up_only_when_fresh_and_usable() -> None:
    """Board tile graph 'Algos' P(Up)' needs the vote's history since the open, not just since page load."""
    from types import SimpleNamespace

    from ticklock.engine.runner import ENSEMBLE_EVERY_S
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    a, b, c = _ctxs()[:3]
    now = now_ms()
    for ctx in (a, b, c):
        ctx.fv = SimpleNamespace(p_up=0.6)  # type: ignore[assignment]
    a.ensemble = {"at": now, "p_up": 0.71234567, "usable": True}
    b.ensemble = {"at": now, "p_up": 0.8, "usable": False}                                   # warming up: not drawn
    c.ensemble = {"at": now - 4 * ENSEMBLE_EVERY_S * 1000, "p_up": 0.8, "usable": True}     # stale: not drawn
    eng.markets = {x.slug: x for x in (a, b, c)}
    pts = eng._series_points(now)
    assert pts[a.slug][0] == now and pts[a.slug][1] == 0.6 and pts[a.slug][3] == 0.71235
    assert pts[b.slug][3] is None and pts[c.slug][3] is None
