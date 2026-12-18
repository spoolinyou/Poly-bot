"""The replay's spot composite comes from the recorded spot quotes as the Engine built it live (D76):
median mid of the quotes under 3 s old, at least two exchanges, the last price when a quote is crossed."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.research import backtest, spotpath

T = 1_798_000_000 - 1_798_000_000 % 300            # a window open; spot rows start 70 s before it
ASSET = "zzt"                                       # not a real coin: nothing else in the shared test DB


def _tick(ex: str, s: int, bid: str | None, ask: str | None, last: str | None = None, age_ms: int = 200) -> m.SpotTick:
    return m.SpotTick(exchange=ex, symbol=ASSET, ts=datetime.fromtimestamp(s, UTC),
                      bid=Decimal(bid) if bid else None, ask=Decimal(ask) if ask else None,
                      last=Decimal(last) if last else None, buy_vol=Decimal(0), sell_vol=Decimal(0),
                      exchange_ms=None, received_ms=s * 1000 - age_ms)


@pytest.fixture
async def clean(app: Any) -> Any:
    yield
    async with session_scope() as s:
        await s.execute(delete(m.SpotTick).where(m.SpotTick.symbol == ASSET))
        await s.execute(delete(m.IndexTick).where(m.IndexTick.asset == ASSET))


async def test_composite_is_the_median_of_fresh_quotes_from_two_or_more_exchanges(clean: Any) -> None:
    async with session_scope() as s:
        for k in range(-70, 1):                                    # 71 seconds: two exchanges agree on 100
            s.add(_tick("a", T + k, "99.9", "100.1"))
            s.add(_tick("b", T + k, "99.8", "100.2"))
            s.add(m.IndexTick(asset=ASSET, ts=datetime.fromtimestamp(T + k, UTC), value=Decimal("100.5"),
                              tick_count=1, received_ms=(T + k) * 1000))
        s.add(_tick("c", T - 70, "104", "106"))                    # a third: median of 100, 100, 105 = 100
        s.add(_tick("c", T - 69, "200", "202", age_ms=3500))       # too old: left out
        s.add(_tick("c", T - 68, "103", "101", last="102"))        # crossed quote: its last price counts
    async with session_scope() as s:
        args = {"a": ASSET, "lo": datetime.fromtimestamp(T - 70, UTC), "hi": datetime.fromtimestamp(T + 1, UTC),
                "max_age": spotpath.MAX_QUOTE_AGE_MS, "min_n": spotpath.MIN_EXCHANGES}
        got = {int(sec): float(mid) for sec, mid in (await s.execute(spotpath.COMPOSITE_SQL, args)).all()}
        assert len(got) == 71
        assert got[T - 70] == pytest.approx(100.0) and got[T - 69] == pytest.approx(100.0)
        assert got[T - 68] == pytest.approx(100.0)                 # median of 100, 100, 102
        lone = {**args, "min_n": 3}
        assert {int(r[0]) for r in (await s.execute(spotpath.COMPOSITE_SQL, lone)).all()} == {T - 70, T - 68}

        md = backtest.MarketData("zz", ASSET, "5m", T, T + 300, 2, Decimal(100), "UP", Decimal("0.095"), "recorded",
                                 [backtest.Snapshot(T, 100.5, None, None)])
        counts = await spotpath.attach(s, [md])
    assert counts == {"snapshots": 1, "with_spot": 1}
    sp = md.snapshots[0].spot
    assert sp is not None and sp.raw_now == pytest.approx(100.5)   # composite 100 + basis 0.5 (A − its mean)
    assert sp.raw_past == {}                                         # not the final minute
