"""Data recorder: every target market's book, trades, price to beat and outcome; the
settlement index; spot quotes and trade flow; per-feed latency and gaps.

Writes are batched once per second. Exchange and local timestamps are kept in ms.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert

from ticklock import hard_rules
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.feeds.base import FeedMonitor
from ticklock.feeds.spot import SpotState
from ticklock.timeutil import from_ms, now_ms
from ticklock.venue.models import Book, IndexPoint, Trade

log = logging.getLogger(__name__)


def _levels(levels: list[Any], n: int = 10) -> list[list[str]]:
    return [[str(lv.price), str(lv.qty)] for lv in levels[:n]]


FLUSH_MAX_ROWS = 2000      # per table per flush (about 30 ms of loop time); a backlog drains over a few seconds

class Recorder:
    def __init__(self, enabled: bool = True, book_min_interval_ms: int = 250) -> None:
        self.enabled = enabled
        self.book_min_interval_ms = book_min_interval_ms
        self._index: deque[dict[str, Any]] = deque()
        self._books: deque[dict[str, Any]] = deque()
        self._trades: deque[dict[str, Any]] = deque()
        self._spot: deque[dict[str, Any]] = deque()
        self._health: deque[dict[str, Any]] = deque()
        self._last_book: dict[str, tuple[int, Any]] = {}
        self.rows_written = 0
        self.write_errors = 0
        self.last_flush_ms: int | None = None
        self._stop = asyncio.Event()
        # Also handed every row as it is queued (the live inputs of the algorithm ensemble, D38), so live
        # features are built from exactly what research reads back from the database.
        self.listener: Callable[[str, list[dict[str, Any]]], None] | None = None

    def _tell(self, kind: str, rows: list[dict[str, Any]]) -> None:
        if self.listener is not None and rows:
            try:
                self.listener(kind, rows)
            except Exception:                       # the recorder must never stop for a listener
                log.exception("recorder listener failed on %s rows", kind)

    # ------------------------------------------------------------ enqueue
    def index(self, p: IndexPoint, received_ms: int) -> None:
        row = {"asset": p.asset, "ts": from_ms(p.second * 1000), "value": p.value,
               "tick_count": p.tick_count, "received_ms": received_ms}
        self._index.append(row)
        self._tell("index", [row])

    def book(self, b: Book) -> None:
        sig = (tuple((lv.price, lv.qty) for lv in b.bids[:10]), tuple((lv.price, lv.qty) for lv in b.asks[:10]), b.state)
        last = self._last_book.get(b.slug)
        if last and (last[1] == sig or b.local_ms - last[0] < self.book_min_interval_ms):
            return
        self._last_book[b.slug] = (b.local_ms, sig)
        row = {
            "slug": b.slug, "ts": from_ms(b.local_ms), "exchange_ms": b.exchange_ms,
            "best_bid": b.best_bid, "best_ask": b.best_ask, "bid_depth": b.depth("bid"), "ask_depth": b.depth("ask"),
            "bids": _levels(b.bids), "asks": _levels(b.asks), "state": b.state or None,
        }
        self._books.append(row)
        self._tell("book", [row])

    def forget(self, slug: str) -> None:
        self._last_book.pop(slug, None)

    def trade(self, t: Trade) -> None:
        row = {"ts": from_ms(t.local_ms), "slug": t.slug, "exchange_ms": t.exchange_ms,
               "price": t.price, "qty": t.qty, "taker_side": t.taker_side or None}
        self._trades.append(row)
        self._tell("trade", [row])

    def spot_second(self, state: SpotState, second_ms: int) -> None:
        flow = state.take_flow()
        rows = []
        for (ex, asset), q in state.quotes.items():
            if second_ms - q.local_ms > 5000:
                continue
            f = flow.get((ex, asset), [Decimal(0), Decimal(0)])
            rows.append({"exchange": ex, "symbol": asset, "ts": from_ms(second_ms), "bid": q.bid, "ask": q.ask,
                         "last": q.last, "buy_vol": f[0], "sell_vol": f[1], "exchange_ms": None,
                         "received_ms": q.local_ms})
        self._spot.extend(rows)
        self._tell("spot", rows)

    def engine_health(self, lag_max_ms: float, at_ms: int) -> None:
        """'engine:loop' sample: stale if the event loop ran ≥ FEED_STALE_SLACK_MS late in the last
        interval. Research trusts our recording of a market only where these samples are all ok."""
        self._health.append({"feed": "engine:loop", "ts": from_ms(at_ms), "latency_ms": round(lag_max_ms, 1),
                             "age_ms": None, "msgs": 0, "gaps": 0,
                             "status": "ok" if lag_max_ms < hard_rules.FEED_STALE_SLACK_MS else "stale"})

    def feed_health(self, monitors: list[FeedMonitor], at_ms: int) -> None:
        ts = from_ms(at_ms)
        for mon in monitors:
            self._health.append({"feed": mon.name, "ts": ts, "latency_ms": mon.last_latency_ms,
                                 "age_ms": mon.age_ms(at_ms), "msgs": mon.msgs, "gaps": mon.gaps,
                                 "status": mon.status(at_ms)})

    # ------------------------------------------------------------ flush
    async def flush(self) -> int:
        if not self.enabled:
            for q in (self._index, self._books, self._trades, self._spot, self._health):
                q.clear()
            return 0
        batches = [(m.IndexTick, self._index), (m.BookSnapshot, self._books), (m.VenueTrade, self._trades),
                   (m.SpotTick, self._spot), (m.FeedHealth, self._health)]
        written = 0
        for model, q in batches:
            if not q:
                continue
            rows: list[dict[str, Any]] = []
            while q and len(rows) < FLUSH_MAX_ROWS:
                rows.append(q.popleft())
            try:
                async with session_scope() as s:
                    # one cached statement, rows sent in pages (D55). `.values(rows)` compiled a new
                    # statement with a bind per value on every flush: ~0.12 ms of the event loop per
                    # row, and over 32,767 values (~3,300 spot rows) Postgres refused the whole batch.
                    await s.execute(pg_insert(model).on_conflict_do_nothing(), rows)
                written += len(rows)
            except Exception as exc:
                self.write_errors += 1
                log.error("recorder write to %s failed (%s rows): %s", model.__tablename__, len(rows), exc)
        self.rows_written += written
        self.last_flush_ms = now_ms()
        return written

    async def run(self) -> None:
        while not self._stop.is_set():
            await self.flush()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except TimeoutError:
                pass
        await self.flush()

    def stop(self) -> None:
        self._stop.set()

    @property
    def backlog(self) -> int:
        return len(self._index) + len(self._books) + len(self._trades) + len(self._spot) + len(self._health)
