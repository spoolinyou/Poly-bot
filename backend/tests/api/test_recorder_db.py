"""The recorder against a real database (D55): every table written in one cached bulk statement,
a backlog beyond Postgres' 32,767-value limit is written (it used to be refused whole), and a
repeated row is ignored."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.engine.recorder import FLUSH_MAX_ROWS, Recorder
from ticklock.feeds.base import FeedMonitor
from ticklock.venue.models import Book, IndexPoint, Level, Trade

T0 = datetime(2026, 11, 20, tzinfo=UTC)


async def _count(sql: str) -> int:
    async with session_scope() as s:
        return int((await s.execute(text(sql))).scalar_one())


async def test_a_backlog_of_every_table_is_written_in_pages(app: Any) -> None:
    rec = Recorder()
    ms = int(T0.timestamp() * 1000)
    rec.index(IndexPoint("btc", ms // 1000, Decimal("90000.5"), 60), ms + 250)
    rec.book(Book("rec-test-slug", [Level(Decimal("0.52"), Decimal("100"))], [Level(Decimal("0.54"), Decimal("90"))],
                  "MARKET_STATE_OPEN", ms, ms))
    rec.trade(Trade("rec-test-slug", Decimal("0.53"), Decimal("5"), ms, ms, "ORDER_SIDE_BUY"))
    rec.engine_health(12.5, ms)
    rec.feed_health([FeedMonitor("spot:rectest", expected_interval_ms=5000, required=False)], ms)
    n_spot = 4000                                        # × 10 columns = 40,000 values: over the limit
    for i in range(n_spot):
        rec._spot.append({"exchange": f"rx{i % 5}", "symbol": "rectest", "ts": T0 + timedelta(seconds=i // 5),
                          "bid": Decimal("1.23"), "ask": Decimal("1.24"), "last": None, "buy_vol": Decimal(0),
                          "sell_vol": Decimal(0), "exchange_ms": None, "received_ms": ms + i})
    flushes = 0
    while rec.backlog:
        await rec.flush()
        flushes += 1
    assert rec.write_errors == 0
    assert flushes == -(-n_spot // FLUSH_MAX_ROWS)
    assert await _count("SELECT count(*) FROM spot_ticks WHERE symbol = 'rectest'") == n_spot
    assert await _count("SELECT count(*) FROM book_snapshots WHERE slug = 'rec-test-slug'") == 1
    assert await _count("SELECT count(*) FROM venue_trades WHERE slug = 'rec-test-slug'") == 1
    assert await _count("SELECT count(*) FROM feed_health WHERE feed IN ('engine:loop', 'spot:rectest') "
                        f"AND ts = '{T0.isoformat()}'") == 2
    async with session_scope() as s:
        v = (await s.execute(select(m.IndexTick.value).where(m.IndexTick.asset == "btc", m.IndexTick.ts == T0))).scalar_one()
        bids = (await s.execute(select(m.BookSnapshot.bids).where(m.BookSnapshot.slug == "rec-test-slug"))).scalar_one()
    assert v == Decimal("90000.5") and bids == [["0.52", "100"]]

    # the same rows again (a retry after a reconnect): ignored, not an error
    rec.index(IndexPoint("btc", ms // 1000, Decimal("90000.5"), 60), ms + 250)
    await rec.flush()
    assert rec.write_errors == 0
    async with session_scope() as s:
        n = (await s.execute(select(func.count()).select_from(m.IndexTick).where(m.IndexTick.ts == T0))).scalar_one()
    assert n == 1
