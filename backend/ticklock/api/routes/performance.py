"""Performance: honest results per mode (paper, live, backtest — never mixed), call accuracy, calibration.

Every rate carries n and a 95% Wilson interval; P&L and EV are after fees and slippage.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, db, require_user
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.research import stats as rs
from ticklock.strategies import CANDIDATES

router = APIRouter(prefix="/api/performance", tags=["performance"])
CALL_STATES = ("LEAN", "CALLED", "LOCKED", "LOCKED_AT_RISK", "FLIPPED")


def summarize(pnls: list[float], fees: list[float], slip: list[float]) -> dict[str, Any]:
    n = len(pnls)
    if n == 0:
        return {"n": 0, "wins": 0, "win_rate": None, "win_ci": None, "pnl": 0.0, "fees": 0.0, "slippage": 0.0,
                "expectancy": None, "ev_ci": None, "max_drawdown": 0.0, "profit_factor": None}
    ts = rs.trade_stats(pnls, fees, slip)
    mean = sum(pnls) / n
    ev_ci = None
    if n >= 2:
        sd = math.sqrt(sum((x - mean) ** 2 for x in pnls) / (n - 1))
        half = 1.96 * sd / math.sqrt(n)
        ev_ci = [mean - half, mean + half]
    pf = ts.profit_factor if ts.profit_factor is not None and math.isfinite(ts.profit_factor) else None
    return {"n": n, "wins": ts.wins, "win_rate": ts.win_rate, "win_ci": list(ts.win_ci), "pnl": ts.pnl,
            "fees": ts.fees, "slippage": ts.slippage, "expectancy": ts.expectancy, "ev_ci": ev_ci,
            "max_drawdown": ts.max_drawdown, "profit_factor": pf}


def group(rows: list[m.BotTrade], key: Any) -> list[dict[str, Any]]:
    buckets: dict[str, list[m.BotTrade]] = defaultdict(list)
    for r in rows:
        buckets[str(key(r))].append(r)
    out = []
    for k, rs_ in buckets.items():
        pnls = [float(r.pnl or 0) for r in rs_]
        wins = sum(1 for x in pnls if x > 0)
        out.append({"key": k, "n": len(pnls), "wins": wins, "win_rate": wins / len(pnls),
                    "win_ci": list(rs.wilson(wins, len(pnls))), "pnl": sum(pnls), "ev": sum(pnls) / len(pnls)})
    return sorted(out, key=lambda x: -x["n"])


@router.get("")
async def performance(mode: str = Query("paper", pattern="^(paper|live|backtest)$"), strategy: str = "",
                      days: int = Query(30, ge=1, le=3650), bot: str = Query("", pattern="^(|crackerbot|squawk)$"),
                      auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    names = [c.id for c in CANDIDATES if not bot or c.bot == bot]
    if mode == "backtest":
        srows = (await session.execute(select(m.Strategy))).scalars().all()
        pick = [r for r in srows if (not strategy or r.id == strategy) and r.id in names]
        hs = [(r.stats or {}) for r in pick if (r.stats or {}).get("n")]
        n = sum(int(h["n"]) for h in hs)
        wins = sum(int(h.get("wins") or 0) for h in hs)
        pnl = sum(float(h.get("pnl") or 0) for h in hs)
        st = {"n": n, "wins": wins, "win_rate": wins / n if n else None, "win_ci": list(rs.wilson(wins, n)) if n else None,
              "pnl": pnl, "fees": sum(float(h.get("fees") or 0) for h in hs),
              "slippage": sum(float(h.get("slippage") or 0) for h in hs), "expectancy": pnl / n if n else None,
              "ev_ci": None, "max_drawdown": max([float(h.get("max_drawdown") or 0) for h in hs] or [0.0]),
              "profit_factor": None}
        by_strategy = [{"key": r.id, "n": int((r.stats or {}).get("n") or 0), "wins": int((r.stats or {}).get("wins") or 0),
                        "win_rate": (r.stats or {}).get("win_rate"), "win_ci": (r.stats or {}).get("win_ci"),
                        "pnl": float((r.stats or {}).get("pnl") or 0), "ev": (r.stats or {}).get("expectancy")}
                       for r in pick if (r.stats or {}).get("n")]
        return {"mode": mode, "source": "latest research run, untouched 20% holdout", "stats": st, "equity": [],
                "breakdowns": {"strategy": by_strategy}, "strategies": names,
                "note": "Backtest totals add up each strategy's holdout trades; one market can appear under several strategies."}
    since = datetime.now(UTC) - timedelta(days=days)
    q = select(m.BotTrade).where(m.BotTrade.mode == mode, m.BotTrade.closed_at.is_not(None),
                                 m.BotTrade.pnl.is_not(None), m.BotTrade.closed_at >= since)
    if strategy:
        q = q.where(m.BotTrade.strategy_id == strategy)
    if bot:
        q = q.where(m.BotTrade.strategy_id.in_(names))
    rows = list((await session.execute(q.order_by(m.BotTrade.closed_at))).scalars().all())
    pnls = [float(r.pnl or 0) for r in rows]
    eq, cum = [], 0.0
    for r, p in zip(rows, pnls, strict=True):
        cum += p
        closed = r.closed_at or datetime.now(UTC)
        eq.append([int(closed.timestamp() * 1000), round(cum, 4)])
    return {
        "mode": mode, "source": f"{mode} trades closed in the last {days} days", "strategies": names, "bot": bot or None,
        "bots": {c.id: c.bot for c in CANDIDATES},
        "stats": summarize(pnls, [float(r.fees) for r in rows], [float(r.slippage or 0) for r in rows]),
        "equity": eq,
        "breakdowns": {"state": group(rows, lambda r: r.state_at_entry), "asset": group(rows, lambda r: r.asset),
                       "horizon": group(rows, lambda r: r.horizon), "strategy": group(rows, lambda r: r.strategy_id),
                       "hour": sorted(group(rows, lambda r: f"{r.hour_utc:02d}:00"), key=lambda x: x["key"])},
    }


SIGNALS_CACHE_S = 300
_signals_locks: dict[int, asyncio.Lock] = {}

# Everything is counted in the database (D51): the last call per settled market and its result, and the
# model's probability in ten bins. Loading every signal event into Python took 36 s on production data
# and held up every other request.
_LAST_CALLS = text("""
    WITH last AS (
      SELECT DISTINCT ON (se.slug) se.state, se.side, mk.outcome
      FROM signal_events se JOIN markets mk ON mk.slug = se.slug
      WHERE mk.outcome IN ('UP', 'DOWN') AND mk.window_end >= :since AND se.ts <= mk.window_end
        AND se.state = ANY(:states)
      ORDER BY se.slug, se.ts DESC)
    SELECT state, count(*) AS n, count(*) FILTER (WHERE side = outcome) AS correct
    FROM last WHERE side IN ('UP', 'DOWN') GROUP BY state""")
_CALIBRATION = text("""
    SELECT least(floor(se.fair_up * 10), 9)::int AS b, count(*) AS n, avg(se.fair_up)::float8 AS predicted,
           avg(CASE WHEN mk.outcome = 'UP' THEN 1.0 ELSE 0.0 END)::float8 AS observed,
           sum(power(se.fair_up - CASE WHEN mk.outcome = 'UP' THEN 1 ELSE 0 END, 2))::float8 AS sq
    FROM signal_events se JOIN markets mk ON mk.slug = se.slug
    WHERE mk.outcome IN ('UP', 'DOWN') AND mk.window_end >= :since AND se.ts <= mk.window_end
      AND se.fair_up IS NOT NULL
    GROUP BY 1 ORDER BY 1""")


async def compute_signal_accuracy(session: AsyncSession, days: int) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (await session.execute(_LAST_CALLS, {"since": since, "states": list(CALL_STATES)})).all()
    states = [{"state": st, "n": int(n), "correct": int(c), "rate": int(c) / int(n) if n else None,
               "ci": list(rs.wilson(int(c), int(n))) if n else None} for st, n, c in rows]
    order = {s: i for i, s in enumerate(("LOCKED", "LOCKED_AT_RISK", "CALLED", "FLIPPED", "LEAN"))}
    states.sort(key=lambda x: order.get(str(x["state"]), 9))
    cal = (await session.execute(_CALIBRATION, {"since": since})).all()
    total = sum(int(r.n) for r in cal)
    bins = [{"lo": r.b / 10, "hi": (r.b + 1) / 10, "predicted": r.predicted, "observed": r.observed, "n": int(r.n)}
            for r in cal]
    brier = sum(float(r.sq) for r in cal) / total if total else None
    return {"days": days, "states": states, "calibration": {"bins": bins, "brier": brier, "n": total}}


async def warm_signal_accuracy(days: int = 30) -> None:
    """Keep the Performance page's default answer fresh in the background (D51): the query takes ~25 s on
    production data, so no viewer should be the one who waits for it."""
    from ticklock.db.session import session_scope
    lock = _signals_locks.setdefault(days, asyncio.Lock())
    async with lock, session_scope() as session:
        out = await compute_signal_accuracy(session, days)
    with contextlib.suppress(Exception):
        await redis().set(f"ticklock:perf:signals:{days}", json.dumps(out), ex=SIGNALS_CACHE_S * 2)


async def signal_accuracy_warmer(every_s: float = 240.0) -> None:
    import logging
    log = logging.getLogger("ticklock.api")
    while True:
        try:
            await warm_signal_accuracy()
        except Exception:
            log.exception("warming signal accuracy failed (the page computes it on demand)")
        await asyncio.sleep(every_s)


@router.get("/signals")
async def signal_accuracy(days: int = Query(30, ge=1, le=3650), auth: Auth = Depends(require_user),
                          session: AsyncSession = Depends(db)) -> dict[str, Any]:
    """Was the last call before the close right? Graded against the official settlement. Cached for
    5 minutes (it only changes as markets settle), and computed once at a time per period."""
    key = f"ticklock:perf:signals:{days}"
    try:
        hit = await redis().get(key)
        if hit:
            return json.loads(hit)        # type: ignore[no-any-return]
    except Exception:
        hit = None
    lock = _signals_locks.setdefault(days, asyncio.Lock())
    async with lock:                      # a second viewer waits for the first answer instead of recomputing
        with contextlib.suppress(Exception):
            hit = await redis().get(key)
            if hit:
                return json.loads(hit)    # type: ignore[no-any-return]
        out = await compute_signal_accuracy(session, days)
        with contextlib.suppress(Exception):
            await redis().set(key, json.dumps(out), ex=SIGNALS_CACHE_S)
        return out
