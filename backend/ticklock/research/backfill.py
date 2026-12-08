"""Backfill history the venue serves (Section 4.1 step 4): settled Up/Down windows with
their stamps, ~1-minute market prices, and the 1-minute settlement index.

Runs in the research container at a gentle pace (≤ 2 requests/s, far under the 25/s
limit) and resumes where it stopped. Data is labelled lower fidelity than our own
tick recording (1-minute prices, no depth) and backtests say which they used.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.settings import get_settings
from ticklock.store import upsert_market
from ticklock.timeutil import from_ms, now_ms
from ticklock.venue.client import VenueClient, VenueError, make_client
from ticklock.venue.models import UpDownMarket
from ticklock.venue.rules import parse_rules

log = logging.getLogger("ticklock.backfill")

PRIORITY = {"1h": 0, "15m": 1, "5m": 2, "1d": 3}


async def backfill_markets(client: VenueClient, days: int = 40) -> int:
    """Settled Up/Down windows (stamps + outcomes) for the last `days`, newest first."""
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    total = 0
    offset = 0
    while True:
        try:
            page = await client.list_markets_page(offset=offset, closed=True, end_date_min=since)
        except VenueError as exc:
            log.warning("closed-market page %s failed: %s", offset, exc)
            break
        from ticklock.venue.models import parse_market
        markets = [mk for mk in (parse_market(p) for p in page) if mk and mk.asset_class == "ASSET_CLASS_CRYPTO"]
        if markets:
            async with session_scope() as s:
                for mk in markets:
                    await upsert_market(s, mk, parse_rules(mk))
            total += len(markets)
        if len(page) < 100:
            break
        offset += 100
        await asyncio.sleep(0.5)
    return total


async def backfill_index_minutes(client: VenueClient, assets: list[str], days: int = 40) -> int:
    """1-minute settlement index, 60 hours per request (3600-candle cap)."""
    added = 0
    end = now_ms() // 1000
    start = end - days * 86400
    async with session_scope() as s:
        have = {a: (await s.execute(select(func.max(m.IndexMinute.ts)).where(m.IndexMinute.asset == a))).scalar()
                for a in assets}
    for asset in assets:
        last = have.get(asset)
        cursor = int(last.timestamp()) + 60 if last is not None else start
        while cursor < end - 60:
            chunk_end = min(end, cursor + 3599 * 60)
            try:
                data = await client.index_history([asset], cursor, chunk_end, "ASSET_PRICE_BUCKET_1M")
            except VenueError as exc:
                log.warning("index minutes %s failed: %s", asset, exc)
                break
            rows = []
            for series in data.get("series") or []:
                for c in series.get("candles") or []:
                    if int(c.get("tickCount") or 0) == 0:
                        continue
                    rows.append({"asset": asset, "ts": from_ms(int(c["timestamp"]) * 1000), "close": Decimal(c["close"])})
            if rows:
                async with session_scope() as s:
                    for i in range(0, len(rows), 2000):
                        await s.execute(pg_insert(m.IndexMinute).values(rows[i:i + 2000]).on_conflict_do_nothing())
                added += len(rows)
            cursor = chunk_end + 60
            await asyncio.sleep(0.5)
    return added


async def backfill_price_points(client: VenueClient, max_markets: int = 3000, max_age_days: int = 30) -> int:
    """~1-minute market prices for settled windows we don't have yet (1h and 15m first)."""
    cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
    async with session_scope() as s:
        done = set((await s.execute(select(m.PricePoint.slug).distinct())).scalars())
        rows = (await s.execute(select(m.Market).where(m.Market.outcome.is_not(None), m.Market.window_end >= cutoff)
                                .order_by(m.Market.window_end.desc()))).scalars().all()
    todo = sorted((r for r in rows if r.slug not in done and r.horizon in PRIORITY),
                  key=lambda r: (PRIORITY[r.horizon], -r.window_end.timestamp()))[:max_markets]
    added = 0
    for mk in todo:
        start = int(mk.window_start.timestamp()) - 120
        end = int(mk.window_end.timestamp())
        try:
            data = await client.price_history(mk.slug, **{"timestamp.startTimestamp": start,
                                                          "timestamp.endTimestamp": end, "fidelity": 1})
        except VenueError as exc:
            log.debug("price history %s failed: %s", mk.slug, exc)
            await asyncio.sleep(0.5)
            continue
        pts = [{"slug": mk.slug, "ts": from_ms(int(p["timestamp"]) * 1000),
                "long_price": Decimal(str(p["longPrice"])) if p.get("longPrice") is not None else None,
                "short_price": Decimal(str(p["shortPrice"])) if p.get("shortPrice") is not None else None}
               for p in data.get("history") or [] if p.get("timestamp")]
        if not pts:   # mark as attempted so we don't retry forever
            pts = [{"slug": mk.slug, "ts": mk.window_start, "long_price": None, "short_price": None}]
        async with session_scope() as s:
            await s.execute(pg_insert(m.PricePoint).values(pts).on_conflict_do_nothing())
        added += len(pts)
        await asyncio.sleep(0.5)
    return added


async def run_backfill(client: VenueClient | None = None, quick: bool = False) -> dict[str, int]:
    own = client is None
    client = client or make_client(get_settings())
    try:
        mk = await backfill_markets(client, days=7 if quick else 40)
        idx = await backfill_index_minutes(client, ["btc", "eth", "sol", "xrp"], days=7 if quick else 40)
        px = await backfill_price_points(client, max_markets=200 if quick else 3000)
        return {"markets": mk, "index_minutes": idx, "price_points": px}
    finally:
        if own:
            await client.close()


def market_from_row(r: m.Market) -> UpDownMarket:
    """Rebuild a typed market from the DB row (for research)."""
    return UpDownMarket(
        slug=r.slug, market_id=r.market_id, question="", rules_text=r.rules_text, asset=r.asset,
        asset_class="ASSET_CLASS_CRYPTO", index_symbol=r.index_symbol, horizon=r.horizon,
        window_start_ms=int(r.window_start.timestamp() * 1000), window_end_ms=int(r.window_end.timestamp() * 1000),
        price_to_beat=r.price_to_beat, settlement_price=r.settlement_price, price_decimals=r.price_decimals,
        status=r.status, ep3_status="", active=False, closed=True, fee_coefficient=r.fee_coefficient,
        tick_size=r.tick_size, min_qty=r.min_qty, best_bid=None, best_ask=None, listed_ms=None, expires_ms=None,
        resolved_outcome=r.outcome if r.outcome in ("UP", "DOWN") else None,   # rows graded from the venue's result (D74)
    )
