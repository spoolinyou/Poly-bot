"""Market detail: metadata, rule text, the signal timeline, and chart series."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api import security as sec
from ticklock.api.deps import Auth, db, require_user
from ticklock.api.routes.bot import trade_out
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.engine.live import KEY_FAIR_SERIES

router = APIRouter(prefix="/api/markets", tags=["markets"])


def _num(x: Any) -> str | None:
    return None if x is None else str(x)


@router.get("/recent")
async def recent(asset: str = "", horizon: str = "", limit: int = Query(50, ge=1, le=200),
                 auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    q = select(m.Market).where(m.Market.outcome.is_not(None))
    if asset:
        q = q.where(m.Market.asset == asset)
    if horizon:
        q = q.where(m.Market.horizon == horizon)
    rows = (await session.execute(q.order_by(desc(m.Market.window_end)).limit(limit))).scalars().all()
    return {"markets": [{"slug": r.slug, "asset": r.asset, "horizon": r.horizon, "window_end": r.window_end.isoformat(),
                         "price_to_beat": _num(r.price_to_beat), "settlement_price": _num(r.settlement_price),
                         "outcome": r.outcome} for r in rows]}


@router.get("/{slug}")
async def market(slug: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    r = await session.get(m.Market, slug)
    if r is None:
        raise HTTPException(404, "PolyCracker hasn't seen that market.")
    sigs = (await session.execute(select(m.SignalEvent).where(m.SignalEvent.slug == slug)
                                  .order_by(m.SignalEvent.ts).limit(500))).scalars().all()
    out: dict[str, Any] = {
        "market": {"slug": r.slug, "asset": r.asset, "horizon": r.horizon, "index_symbol": r.index_symbol,
                   "window_start": r.window_start.isoformat(), "window_end": r.window_end.isoformat(),
                   "price_to_beat": _num(r.price_to_beat), "settlement_price": _num(r.settlement_price),
                   "outcome": r.outcome, "status": r.status, "rule_status": r.rule_status, "rule_reason": r.rule_reason,
                   "rules_text": r.rules_text, "fee_coefficient": _num(r.fee_coefficient), "tick_size": str(r.tick_size),
                   "min_qty": str(r.min_qty)},
        "signals": [{"ts": s.ts.isoformat(), "state": s.state, "prev_state": s.prev_state, "side": s.side,
                     "confidence": float(s.confidence) if s.confidence is not None else None,
                     "edge": float(s.edge) if s.edge is not None else None,
                     "fair_up": float(s.fair_up) if s.fair_up is not None else None,
                     "market_price": float(s.market_price) if s.market_price is not None else None,
                     "reason": s.reason, "call": (s.inputs or {}).get("call")} for s in sigs],
    }
    if sec.role_at_least(auth.user.role, "admin"):
        trades = (await session.execute(select(m.BotTrade).where(m.BotTrade.slug == slug)
                                        .order_by(m.BotTrade.opened_at))).scalars().all()
        out["trades"] = [trade_out(t) for t in trades]
    return out


@router.get("/{slug}/series")
async def series(slug: str, auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    r = await session.get(m.Market, slug)
    if r is None:
        raise HTTPException(404, "PolyCracker hasn't seen that market.")
    start = r.window_start - timedelta(minutes=2)
    end = r.window_end + timedelta(seconds=5)
    idx = (await session.execute(select(m.IndexTick.ts, m.IndexTick.value).where(
        m.IndexTick.asset == r.asset, m.IndexTick.ts >= start, m.IndexTick.ts <= end).order_by(m.IndexTick.ts)
        .limit(20_000))).all()
    sec_bucket = func.date_trunc("second", m.SpotTick.ts)
    mid = (m.SpotTick.bid + m.SpotTick.ask) / 2
    spot = (await session.execute(select(sec_bucket, func.percentile_cont(0.5).within_group(mid)).where(
        m.SpotTick.symbol == r.asset, m.SpotTick.ts >= start, m.SpotTick.ts <= end,
        m.SpotTick.bid.is_not(None), m.SpotTick.ask.is_not(None)).group_by(sec_bucket).order_by(sec_bucket)
        .limit(20_000))).all()
    fair: list[Any] = []
    try:
        raw = await redis().lrange(KEY_FAIR_SERIES.format(slug=slug), 0, -1)
        fair = [json.loads(x) for x in raw]
    except Exception:
        fair = []
    if not fair:   # after the 2 h cache: rebuild a coarse series from the signal log
        sigs = (await session.execute(select(m.SignalEvent.ts, m.SignalEvent.fair_up, m.SignalEvent.market_price).where(
            m.SignalEvent.slug == slug).order_by(m.SignalEvent.ts))).all()
        fair = [[int(t.timestamp() * 1000), float(f) if f is not None else None, float(p) if p is not None else None]
                for t, f, p in sigs]
    # What each side cost through the window: best bid / ask of the Up book, one point a second.
    quotes = (await session.execute(select(m.BookSnapshot.ts, m.BookSnapshot.best_bid, m.BookSnapshot.best_ask).where(
        m.BookSnapshot.slug == slug, m.BookSnapshot.ts >= start, m.BookSnapshot.ts <= end)
        .order_by(m.BookSnapshot.ts).limit(40_000))).all()
    book: list[list[Any]] = []
    for t, bid, ask in quotes:
        row = [int(t.timestamp()) * 1000, float(bid) if bid is not None else None, float(ask) if ask is not None else None]
        if book and book[-1][0] == row[0]:
            book[-1] = row          # keep the last quote of each second
        else:
            book.append(row)
    return {"book": book,
            "index": [[int(t.timestamp() * 1000), float(v)] for t, v in idx],
            "spot": [[int(t.timestamp() * 1000), float(v)] for t, v in spot if v is not None],
            "fair": fair}
