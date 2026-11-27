"""Performance: honest results per mode (paper, live, backtest — never mixed), call accuracy, calibration.

Every rate carries n and a 95% Wilson interval; P&L and EV are after fees and slippage.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, db, require_user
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
                      days: int = Query(30, ge=1, le=3650), auth: Auth = Depends(require_user),
                      session: AsyncSession = Depends(db)) -> dict[str, Any]:
    names = [c.id for c in CANDIDATES]
    if mode == "backtest":
        srows = (await session.execute(select(m.Strategy))).scalars().all()
        pick = [r for r in srows if not strategy or r.id == strategy]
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
    rows = list((await session.execute(q.order_by(m.BotTrade.closed_at))).scalars().all())
    pnls = [float(r.pnl or 0) for r in rows]
    eq, cum = [], 0.0
    for r, p in zip(rows, pnls, strict=True):
        cum += p
        closed = r.closed_at or datetime.now(UTC)
        eq.append([int(closed.timestamp() * 1000), round(cum, 4)])
    return {
        "mode": mode, "source": f"{mode} trades closed in the last {days} days", "strategies": names,
        "stats": summarize(pnls, [float(r.fees) for r in rows], [float(r.slippage or 0) for r in rows]),
        "equity": eq,
        "breakdowns": {"state": group(rows, lambda r: r.state_at_entry), "asset": group(rows, lambda r: r.asset),
                       "horizon": group(rows, lambda r: r.horizon), "strategy": group(rows, lambda r: r.strategy_id),
                       "hour": sorted(group(rows, lambda r: f"{r.hour_utc:02d}:00"), key=lambda x: x["key"])},
    }


@router.get("/signals")
async def signal_accuracy(days: int = Query(30, ge=1, le=3650), auth: Auth = Depends(require_user),
                          session: AsyncSession = Depends(db)) -> dict[str, Any]:
    """Was the last call before the close right? Graded against the official settlement."""
    since = datetime.now(UTC) - timedelta(days=days)
    # One join, so the settled slugs never travel as a parameter list (an IN list of every slug
    # passed asyncpg's 32,767-argument limit on production data and returned a 500).
    sigs = (await session.execute(
        select(m.SignalEvent.slug, m.SignalEvent.state, m.SignalEvent.side, m.SignalEvent.fair_up, m.Market.outcome)
        .join(m.Market, m.Market.slug == m.SignalEvent.slug)
        .where(m.Market.outcome.in_(("UP", "DOWN")), m.Market.window_end >= since,
               m.SignalEvent.ts <= m.Market.window_end)
        .order_by(m.SignalEvent.slug, desc(m.SignalEvent.ts)))).all()
    if not sigs:
        return {"days": days, "states": [], "calibration": {"bins": [], "brier": None, "n": 0}}
    outcome: dict[str, str] = {}
    last: dict[str, tuple[str, str | None]] = {}
    probs: list[float] = []
    outs: list[int] = []
    for slug, state, side, fair, res in sigs:
        outcome[slug] = res or ""          # filtered to UP|DOWN by the query
        if slug not in last and state in CALL_STATES:
            last[slug] = (state, side)
        if fair is not None:
            probs.append(float(fair))
            outs.append(1 if res == "UP" else 0)
    tally: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for slug, (state, side) in last.items():
        if side not in ("UP", "DOWN"):
            continue
        tally[state][0] += 1
        tally[state][1] += int(side == outcome[slug])
    states = [{"state": s, "n": n, "correct": c, "rate": c / n if n else None, "ci": list(rs.wilson(c, n)) if n else None}
              for s, (n, c) in tally.items()]
    order = {s: i for i, s in enumerate(("LOCKED", "LOCKED_AT_RISK", "CALLED", "FLIPPED", "LEAN"))}
    states.sort(key=lambda x: order.get(str(x["state"]), 9))
    bins = [{"lo": b["bin_lo"], "hi": b["bin_hi"], "predicted": b["predicted"], "observed": b["observed"], "n": b["n"]}
            for b in rs.reliability(probs, outs)]
    return {"days": days, "states": states, "calibration": {"bins": bins, "brier": rs.brier(probs, outs), "n": len(probs)}}
