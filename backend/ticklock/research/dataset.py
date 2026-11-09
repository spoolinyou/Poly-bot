"""Build backtest inputs from the database.

A settled market uses our own recording (1 s index + book snapshots) when we have it,
otherwise the venue backfill (1-minute prices + 1-minute index).
"""

from __future__ import annotations

import bisect
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.research.backtest import MarketData, Snapshot
from ticklock.venue.fees import DEFAULT_TAKER_THETA
from ticklock.venue.models import Book, Level

log = logging.getLogger(__name__)


def degraded_slugs(markets: list[tuple[str, str, int, int]], bad: dict[str, list[int]]) -> set[str]:
    """Markets whose window [start_s, end_s] holds a non-ok sample of a feed it depends on
    (`index:<asset>` or `venue:markets`). Our recording of such a market isn't trusted: when the
    Engine was starved (2026-11-04..09), book snapshots were stamped seconds late against a
    correctly-timed index, which a backtest would read as a tradable lag. Those markets use the
    venue's own backfill instead. `markets`: (slug, asset, start_s, end_s); `bad`: feed -> sorted
    epoch seconds of non-ok samples."""
    out = set()
    for slug, asset, start, end in markets:
        for feed in (f"index:{asset}", "venue:markets"):
            ts = bad.get(feed)
            if ts:
                i = bisect.bisect_left(ts, start)
                if i < len(ts) and ts[i] <= end:
                    out.add(slug)
                    break
    return out


def _levels(raw: list[list[str]] | None, reverse: bool) -> list[Level]:
    out = [Level(Decimal(p), Decimal(q)) for p, q in (raw or [])]
    out.sort(key=lambda lv: lv.price, reverse=reverse)
    return out


async def load_markets(days: int = 45, horizons: tuple[str, ...] = ("5m", "15m", "1h"),
                       limit: int = 20000) -> list[MarketData]:
    since = datetime.now(UTC) - timedelta(days=days)
    out: list[MarketData] = []
    async with session_scope() as s:
        rows = (await s.execute(select(m.Market).where(
            m.Market.outcome.is_not(None), m.Market.window_end >= since, m.Market.horizon.in_(horizons),
            m.Market.rule_status == "RECOGNIZED").order_by(m.Market.window_end).limit(limit))).scalars().all()
        if not rows:
            return []
        lo = min(r.window_start for r in rows) - timedelta(hours=2)
        hi = max(r.window_end for r in rows)
        # 1-minute index for every asset over the whole span (cheap)
        minutes: dict[str, dict[int, float]] = defaultdict(dict)
        for asset, ts, close in (await s.execute(select(m.IndexMinute.asset, m.IndexMinute.ts, m.IndexMinute.close)
                                                 .where(m.IndexMinute.ts >= lo, m.IndexMinute.ts <= hi))).all():
            # a 1M candle's close is the statistic at the last second of that minute
            minutes[asset][int(ts.timestamp()) + 59] = float(close)
        slugs = [r.slug for r in rows]
        recorded = set((await s.execute(select(m.BookSnapshot.slug).where(m.BookSnapshot.slug.in_(slugs))
                                        .distinct())).scalars())
        bad: dict[str, list[int]] = defaultdict(list)
        feeds = ["venue:markets"] + [f"index:{a}" for a in sorted({r.asset for r in rows})]
        for feed, ts in (await s.execute(select(m.FeedHealth.feed, m.FeedHealth.ts).where(
                m.FeedHealth.feed.in_(feeds), m.FeedHealth.status != "ok", m.FeedHealth.ts >= lo,
                m.FeedHealth.ts <= hi).order_by(m.FeedHealth.ts))).all():
            bad[feed].append(int(ts.timestamp()))
        degraded = degraded_slugs([(r.slug, r.asset, int(r.window_start.timestamp()), int(r.window_end.timestamp()))
                                   for r in rows if r.slug in recorded], bad)
        if degraded:
            log.info("%d recorded markets had a degraded feed during their window; using venue backfill",
                     len(degraded))
        recorded -= degraded
        points: dict[str, list[tuple[int, Decimal | None, Decimal | None]]] = defaultdict(list)
        for slug, ts, lp, sp in (await s.execute(select(m.PricePoint.slug, m.PricePoint.ts, m.PricePoint.long_price,
                                                       m.PricePoint.short_price).where(m.PricePoint.slug.in_(slugs))
                                                .order_by(m.PricePoint.ts))).all():
            points[slug].append((int(ts.timestamp()), lp, sp))
        for r in rows:
            assert r.outcome is not None and r.price_to_beat is not None
            md = MarketData(r.slug, r.asset, r.horizon, int(r.window_start.timestamp()), int(r.window_end.timestamp()),
                            r.price_decimals, r.price_to_beat, r.outcome, r.fee_coefficient or DEFAULT_TAKER_THETA,
                            "recorded" if r.slug in recorded else "backfill")
            if md.fidelity == "recorded":
                ticks = (await s.execute(select(m.IndexTick.ts, m.IndexTick.value).where(
                    m.IndexTick.asset == r.asset, m.IndexTick.ts >= r.window_start - timedelta(minutes=40),
                    m.IndexTick.ts <= r.window_end))).all()
                md.a_hist = {int(ts.timestamp()): float(v) for ts, v in ticks}
                books = (await s.execute(select(m.BookSnapshot).where(
                    m.BookSnapshot.slug == r.slug).order_by(m.BookSnapshot.ts))).scalars().all()
                last_t = -10
                for b in books:
                    t = int(b.ts.timestamp())
                    if t - last_t < 5 or t not in md.a_hist:
                        continue          # one decision every ≥ 5 s with an index print that second
                    bk = Book(r.slug, _levels(b.bids, True), _levels(b.asks, False), b.state or "", b.exchange_ms,
                              int(b.ts.timestamp() * 1000))
                    md.snapshots.append(Snapshot(t, md.a_hist[t], bk.best_ask, bk.best_bid, bk))
                    last_t = t
            else:
                md.a_hist = {t: v for t, v in minutes.get(r.asset, {}).items()
                             if md.open_s - 7200 <= t <= md.close_s}
                for t, lp, sp in points.get(r.slug, []):
                    t_idx = (t // 60) * 60 - 1          # last A print at or before t
                    if lp is None or sp is None or t_idx not in md.a_hist:
                        continue
                    yes_ask, yes_bid = lp, Decimal(1) - sp
                    md.snapshots.append(Snapshot(t_idx, md.a_hist[t_idx], yes_ask, yes_bid))
            if md.snapshots:
                out.append(md)
    return out
