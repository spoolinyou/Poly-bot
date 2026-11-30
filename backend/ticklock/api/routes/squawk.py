"""SquawkBot page (D63): the honest P&L figure for paper (or live) trades, its trades and triggers, open
positions with their resting floor sells, and the latest backtest. Never mixes paper, live and backtest."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import hard_rules
from ticklock.api.deps import Auth, db, require_user
from ticklock.api.state import redis
from ticklock.db import models as m
from ticklock.engine.live import KEY_BOT
from ticklock.research import stats as rs
from ticklock.research.pnl import breakdown, equity_curve, honest_pnl
from ticklock.store import current_settings
from ticklock.strategies import SQUAWK_SPECS

router = APIRouter(prefix="/api/squawk", tags=["squawk"])
SQUAWK = [s.id for s in SQUAWK_SPECS]
MODE_NAME = {"squawk_cross": "threshold", "squawk_dip": "dip"}


def trade_row(t: m.BotTrade) -> dict[str, Any]:
    d = t.details or {}
    opened = t.opened_at.timestamp()
    return {"id": t.id, "strategy": t.strategy_id, "mode": MODE_NAME.get(t.strategy_id, t.strategy_id), "slug": t.slug,
            "coin": t.asset, "window": t.horizon, "side": t.side, "at_s": opened,
            "closed_s": t.closed_at.timestamp() if t.closed_at else None, "seconds_left": d.get("seconds_left"),
            "price": float(t.avg_cost), "qty": float(t.qty), "fee": float(t.fees), "slippage": float(t.slippage or 0),
            "pnl": float(t.pnl) if t.pnl is not None else None,
            "held_pnl": float(t.held_pnl) if t.held_pnl is not None else None,
            "exit_type": t.exit_reason, "exit_price": float(t.exit_price) if t.exit_price is not None else None,
            "trigger": d.get("trigger"), "floor": d.get("floor"), "phase": d.get("phase"),
            "entry_order": d.get("entry_order"), "outcome": t.outcome}


def _graded(rows: list[m.SquawkTrigger]) -> dict[str, Any]:
    done = [r for r in rows if r.win is not None]
    w = sum(1 for r in done if r.win)
    evs = [float(r.ev_contract) for r in done if r.ev_contract is not None]
    return {"n": len(rows), "graded": len(done), "won": w, "win_rate": w / len(done) if done else None,
            "win_ci": list(rs.wilson(w, len(done))) if done else None,
            "ev_contract": sum(evs) / len(evs) if evs else None}


@router.get("")
async def squawk(mode: str = Query("paper", pattern="^(paper|live)$"), days: int = Query(30, ge=1, le=3650),
                 strategy: str = "", auth: Auth = Depends(require_user),
                 session: AsyncSession = Depends(db)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    ids = [strategy] if strategy in SQUAWK else SQUAWK
    rows = list((await session.execute(select(m.BotTrade).where(
        m.BotTrade.mode == mode, m.BotTrade.strategy_id.in_(ids), m.BotTrade.opened_at >= since)
        .order_by(m.BotTrade.opened_at))).scalars().all())
    closed = [trade_row(t) for t in rows if t.closed_at is not None and t.pnl is not None]
    runtime, version = await current_settings(session)
    per = {sid: honest_pnl([r for r in closed if r["strategy"] == sid]) for sid in ids}
    trig = list((await session.execute(select(m.SquawkTrigger).where(
        m.SquawkTrigger.strategy_id.in_(ids), m.SquawkTrigger.ts >= since))).scalars().all())
    first = min((r["at_s"] for r in closed), default=None)
    last = max((r["closed_s"] or r["at_s"] for r in closed), default=None)
    snap = None
    try:
        raw = await redis().get(KEY_BOT)
        snap = json.loads(raw)["data"] if raw else None
    except Exception:
        snap = None
    job = (await session.execute(select(m.BacktestJob).where(m.BacktestJob.status == "done")
                                 .order_by(desc(m.BacktestJob.finished_at)).limit(20))).scalars().all()
    bt = next((j for j in job if (j.params or {}).get("kind") == "squawk"), None)
    return {
        "label": mode.upper(), "source": f"{mode} SquawkBot trades closed in the last {days} days",
        "live_exits_enabled": hard_rules.LIVE_EXITS_ENABLED,
        "combined": honest_pnl(closed), "strategies": per,
        "equity": equity_curve(closed), "breakdown": breakdown(closed, ("mode", "window", "coin")),
        "trades": list(reversed(closed[-200:])),
        "open": (snap or {}).get("squawk") or {"positions": [], "armed": []},
        "triggers": {"blocked": _graded([r for r in trig if r.kind == "blocked"]),
                     "armed_unfilled": _graded([r for r in trig if r.kind == "armed_unfilled"])},
        "settings": {"version": version, "config_hash": runtime.config_hash()},
        "range": [datetime.fromtimestamp(first, UTC).isoformat() if first else None,
                  datetime.fromtimestamp(last, UTC).isoformat() if last else None],
        "latest_backtest": {"id": bt.id, "finished_at": bt.finished_at.isoformat() if bt.finished_at else None,
                            "label": bt.label} if bt else None,
    }
