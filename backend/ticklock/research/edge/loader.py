"""Read-only access to the recorded data (and Kraken's public perpetual candles).

Every database session is opened with `default_transaction_read_only = on`: a write in this
package would fail at the database, not just by convention.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import numpy as np
import orjson
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ticklock.research.dataset import HISTORY_S, REQUIRED, degraded_slugs
from ticklock.research.edge.config import BOOK_PRE_S, EXCHANGES, HORIZON_S, THETA_TIER1
from ticklock.research.edge.series import NAN, AssetData, MarketData

log = logging.getLogger("ticklock.research.edge")

KRAKEN_PERP = {"btc": "PF_XBTUSD", "eth": "PF_ETHUSD", "sol": "PF_SOLUSD", "xrp": "PF_XRPUSD"}
KRAKEN_URL = "https://futures.kraken.com/api/charts/v1/trade/{symbol}/1m"


def read_only_engine(url: str | None = None) -> AsyncEngine:
    url = url or os.environ["DATABASE_URL"]
    return create_async_engine(url, pool_size=2, max_overflow=0, connect_args={"server_settings": {
        "default_transaction_read_only": "on", "statement_timeout": "120000", "application_name": "ticklock-edge"}})


def _dt(s: int | float) -> datetime:
    return datetime.fromtimestamp(s, UTC)


async def list_markets(conn: AsyncConnection, since_s: int, until_s: int) -> list[dict[str, Any]]:
    """Settled, recognised Up/Down markets whose window ended in [since, until)."""
    rows = (await conn.execute(text(
        "SELECT slug, asset, horizon, extract(epoch FROM window_start)::bigint AS t_open, "
        "extract(epoch FROM window_end)::bigint AS t_close, price_to_beat::float8 AS o, outcome, "
        "fee_coefficient::float8 AS theta FROM markets "
        "WHERE outcome IN ('UP','DOWN') AND price_to_beat IS NOT NULL AND rule_status = 'RECOGNIZED' "
        "AND horizon = ANY(:h) AND window_end >= :lo AND window_end < :hi ORDER BY window_end, slug"),
        {"h": list(HORIZON_S), "lo": _dt(since_s), "hi": _dt(until_s)})).mappings().all()
    return [dict(r) for r in rows]


async def first_clean_second(conn: AsyncConnection) -> int | None:
    """When the Engine began writing `engine:loop` health samples — recordings before that are not
    trusted (DECISIONS D26/D27)."""
    v = (await conn.execute(text("SELECT extract(epoch FROM min(ts))::bigint FROM feed_health "
                                 "WHERE feed = 'engine:loop'"))).scalar()
    return int(v) if v is not None else None


async def trusted(conn: AsyncConnection, markets: list[dict[str, Any]]) -> set[str]:
    """Slugs whose recording is trusted: the same test the backtests use (feeds ok and the Engine
    loop sampled every minute from 40 min before the window to its end)."""
    if not markets:
        return set()
    lo = min(m["t_open"] for m in markets) - HISTORY_S - 120
    hi = max(m["t_close"] for m in markets) + 60
    feeds = [*REQUIRED] + [f"index:{a}" for a in sorted({m["asset"] for m in markets})]
    bad: dict[str, list[int]] = defaultdict(list)
    for feed, ts in (await conn.execute(text(
            "SELECT feed, floor(extract(epoch FROM ts))::bigint FROM feed_health WHERE feed = ANY(:f) AND status <> 'ok' "
            "AND ts >= :lo AND ts <= :hi ORDER BY ts"), {"f": feeds, "lo": _dt(lo), "hi": _dt(hi)})).all():
        bad[feed].append(int(ts))
    covered = {int(r[0]) for r in (await conn.execute(text(
        "SELECT DISTINCT (floor(extract(epoch FROM ts))::bigint / 60) * 60 FROM feed_health WHERE feed = 'engine:loop' "
        "AND ts >= :lo AND ts <= :hi"), {"lo": _dt(lo), "hi": _dt(hi)})).all()}
    deg = degraded_slugs([(m["slug"], m["asset"], m["t_open"], m["t_close"]) for m in markets], bad, covered)
    return {m["slug"] for m in markets} - deg


async def load_asset(conn: AsyncConnection, asset: str, lo: int, hi: int,
                     perp: tuple[np.ndarray, np.ndarray] | None = None) -> AssetData:
    n = hi - lo
    index = np.full(n, NAN)
    avail = np.full(n, NAN)
    for ts, v, rms in (await conn.execute(text(
            "SELECT extract(epoch FROM ts)::bigint, value::float8, received_ms FROM index_ticks "
            "WHERE asset = :a AND ts >= :lo AND ts < :hi"), {"a": asset, "lo": _dt(lo), "hi": _dt(hi)})).all():
        i = int(ts) - lo
        index[i], avail[i] = v, rms / 1000.0
    ex_i = {e: k for k, e in enumerate(EXCHANGES)}
    mid = np.full((len(EXCHANGES), n), NAN)
    spr = np.full((len(EXCHANGES), n), NAN)
    buy, sell = np.zeros(n), np.zeros(n)
    res = await conn.execute(text(
        "SELECT exchange, extract(epoch FROM ts)::bigint, bid::float8, ask::float8, buy_vol::float8, "
        "sell_vol::float8 FROM spot_ticks WHERE symbol = :a AND ts >= :lo AND ts < :hi"),
        {"a": asset, "lo": _dt(lo), "hi": _dt(hi)})
    for ex, ts, b, a, bv, sv in res.all():
        i = int(ts) - lo
        k = ex_i.get(ex)
        if k is not None and b is not None and a is not None and 0 < b <= a:
            mid[k, i] = (a + b) / 2
            spr[k, i] = (a - b) / ((a + b) / 2)
        buy[i] += bv or 0.0
        sell[i] += sv or 0.0
    pt, pc = perp if perp is not None else (np.zeros(0, dtype=np.int64), np.zeros(0))
    return AssetData(asset, lo, index, avail, mid, spr, buy, sell, pt, pc)


def _side(raw: str | None, n_rows: int, i: int, px: np.ndarray, qty: np.ndarray, reverse: bool) -> None:
    lv = orjson.loads(raw) if raw else []
    pairs = sorted(((float(p), float(q)) for p, q in lv), reverse=reverse)[:10]
    for j, (p, q) in enumerate(pairs):
        px[i, j], qty[i, j] = p, q


async def load_market(conn: AsyncConnection, m: dict[str, Any], sibling: dict[str, Any] | None,
                      prior: list[tuple[int, int]], btc_o: float | None) -> MarketData:
    w = m["t_close"] - m["t_open"]
    lo, hi = m["t_open"] - BOOK_PRE_S, m["t_open"] + w // 2 + 3
    rows = (await conn.execute(text(
        "SELECT extract(epoch FROM ts)::float8, bids::text, asks::text FROM book_snapshots "
        "WHERE slug = :s AND ts >= :lo AND ts <= :hi ORDER BY ts"), {"s": m["slug"], "lo": _dt(lo), "hi": _dt(hi)})).all()
    k = len(rows)
    ts = np.fromiter((r[0] for r in rows), dtype=float, count=k)
    bp, bq = np.full((k, 10), NAN), np.full((k, 10), NAN)
    ap, aq = np.full((k, 10), NAN), np.full((k, 10), NAN)
    for i, r in enumerate(rows):
        _side(r[1], k, i, bp, bq, True)
        _side(r[2], k, i, ap, aq, False)
    tr = (await conn.execute(text(
        "SELECT extract(epoch FROM ts)::float8, price::float8, qty::float8, taker_side FROM venue_trades "
        "WHERE slug = :s AND ts >= :lo AND ts <= :hi ORDER BY ts"), {"s": m["slug"], "lo": _dt(lo), "hi": _dt(hi)})).all()
    sign = np.asarray([1.0 if "BUY" in (r[3] or "") else (-1.0 if "SELL" in (r[3] or "") else 0.0) for r in tr])
    md = MarketData(m["slug"], m["asset"], m["horizon"], m["t_open"], m["t_close"], float(m["o"]), m["outcome"],
                    float(m["theta"]) if m["theta"] else THETA_TIER1, ts, bp, bq, ap, aq,
                    np.asarray([r[0] for r in tr], dtype=float), np.asarray([r[1] for r in tr], dtype=float),
                    np.asarray([r[2] for r in tr], dtype=float), sign, prior=prior, btc_price_to_beat=btc_o)
    if sibling is not None:
        sb = (await conn.execute(text(
            "SELECT extract(epoch FROM ts)::float8, best_bid::float8, best_ask::float8 FROM book_snapshots "
            "WHERE slug = :s AND ts >= :lo AND ts <= :hi AND best_bid IS NOT NULL AND best_ask IS NOT NULL "
            "ORDER BY ts"), {"s": sibling["slug"], "lo": _dt(lo - 60), "hi": _dt(hi)})).all()
        md.sib_horizon, md.sib_price_to_beat = sibling["horizon"], float(sibling["o"])
        md.sib_ts = np.asarray([r[0] for r in sb], dtype=float)
        md.sib_bid = np.asarray([r[1] for r in sb], dtype=float)
        md.sib_ask = np.asarray([r[2] for r in sb], dtype=float)
    return md


def fetch_perp(asset: str, lo: int, hi: int, timeout: float = 20.0) -> tuple[np.ndarray, np.ndarray, str]:
    """Kraken Futures 1-minute perpetual candles (public, no key): (open time s, close, note)."""
    import httpx
    sym = KRAKEN_PERP.get(asset)
    if sym is None:
        return np.zeros(0, dtype=np.int64), np.zeros(0), "no symbol"
    t: list[int] = []
    c: list[float] = []
    try:
        with httpx.Client(timeout=timeout) as cl:
            cur = lo
            for _ in range(400):                       # bounded: one request covers a day unless it is cut short
                if cur >= hi:
                    break
                end = min(cur + 86400, hi)
                r = cl.get(KRAKEN_URL.format(symbol=sym), params={"from": cur, "to": end})
                r.raise_for_status()
                body = r.json()
                got = [(int(k["time"]) // 1000, float(k["close"])) for k in body.get("candles", [])]
                for ts_k, close in got:
                    t.append(ts_k)
                    c.append(close)
                # a truncated answer says so: carry on from the last candle instead of skipping the rest
                cur = max(ts_k for ts_k, _ in got) + 60 if body.get("more_candles") and got else end
    except Exception as exc:
        return np.zeros(0, dtype=np.int64), np.zeros(0), f"unreachable: {type(exc).__name__}"
    order = np.argsort(np.asarray(t, dtype=np.int64)) if t else np.zeros(0, dtype=np.int64)
    tt = np.asarray(t, dtype=np.int64)[order]
    keep = np.concatenate([[True], np.diff(tt) > 0]) if tt.shape[0] else np.zeros(0, dtype=bool)
    return tt[keep], np.asarray(c)[order][keep], f"ok: {int(keep.sum())} candles"
