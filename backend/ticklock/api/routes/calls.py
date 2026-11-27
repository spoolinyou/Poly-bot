"""Call ledger: was each type of call right, how confident was it, how early, at what price."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock.api.deps import Auth, db, require_user
from ticklock.db import models as m
from ticklock.research import calls as rc
from ticklock.signals.ledger import TYPE_LABEL

router = APIRouter(prefix="/api/calls", tags=["calls"])

EXPLAIN = {
    "accuracy": "Share of markets where this call's side matched the official outcome.",
    "ci": "95% range for the true accuracy given the sample size (Wilson interval).",
    "break_even": "Average cost of the called side at that moment plus the taker fee. Buying the call "
                  "made money on average only if accuracy beat this (slippage not included here).",
    "edge": "Accuracy minus break-even, in probability points (× $1 per contract).",
    "calibration_gap": "Accuracy minus average confidence: positive = right more often than it claimed.",
    "types": {k: v for k, v in TYPE_LABEL.items()},
    "source": "live = recorded by the Engine as it happened (from 2026-11-09); history = rebuilt from logged "
              "state changes (no checkpoint reads).",
}


async def _rows(session: AsyncSession, days: int, horizon: str | None, asset: str | None, source: str,
                bot_windows_only: bool) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=days)
    q = select(m.CallRecord).where(m.CallRecord.window_end >= since)
    if horizon:
        q = q.where(m.CallRecord.horizon == horizon)
    if asset:
        q = q.where(m.CallRecord.asset == asset)
    if source != "all":
        q = q.where(m.CallRecord.source == source)
    if bot_windows_only:
        q = q.where(m.CallRecord.traded_window.is_(True))
    res = (await session.execute(q.order_by(desc(m.CallRecord.window_end)).limit(60_000))).scalars().all()
    return await asyncio.to_thread(_as_dicts, res)    # tens of thousands of rows: off the event loop (D51)


def _as_dicts(res: Any) -> list[dict[str, Any]]:
    return [{"slug": r.slug, "asset": r.asset, "horizon": r.horizon, "window_end": r.window_end.isoformat(),
             "outcome": r.outcome, "result": r.result, "final_side": r.final_side, "final_state": r.final_state,
             "flips": r.flips, "source": r.source, "reads": r.reads or {}} for r in res]


@router.get("/summary")
async def summary(days: int = Query(30, ge=1, le=90), horizon: str | None = None, asset: str | None = None,
                  source: Literal["all", "live", "history"] = "all", bot_windows_only: bool = False,
                  auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = await _rows(session, days, horizon, asset, source, bot_windows_only)
    out = await asyncio.to_thread(rc.summarize, rows)
    return {**out, "days": days, "filters": {"horizon": horizon, "asset": asset, "source": source,
                                             "bot_windows_only": bot_windows_only},
            "label": "live calls graded against the official settlement (not a backtest)", "explain": EXPLAIN}


@router.get("/recent")
async def recent(limit: int = Query(100, ge=1, le=500), days: int = Query(7, ge=1, le=90), horizon: str | None = None,
                 asset: str | None = None, source: Literal["all", "live", "history"] = "all",
                 auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = await _rows(session, days, horizon, asset, source, False)
    return {"calls": await asyncio.to_thread(rc.recent, rows, limit)}


DEFAULT_TZ = "America/Indiana/Indianapolis"      # the owner's clock; the dashboard sends the viewer's own


@router.get("/today")
async def today(tz: str = Query(DEFAULT_TZ, max_length=64), bot_windows_only: bool = False,
                auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    """Today's signal calls (since 12:00 am in `tz`): right / called and the share, graded from the first
    called side; a call that flipped is not a win (D42). Only settled windows count."""
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        zone, tz = ZoneInfo(DEFAULT_TZ), DEFAULT_TZ
    now = datetime.now(zone)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(m.CallRecord).where(m.CallRecord.window_end >= midnight.astimezone(UTC),
                                   m.CallRecord.source == "live")
    if bot_windows_only:
        q = q.where(m.CallRecord.traded_window.is_(True))
    res = (await session.execute(q.order_by(desc(m.CallRecord.window_end)).limit(20_000))).scalars().all()
    rows = [{"slug": r.slug, "asset": r.asset, "horizon": r.horizon, "window_end": r.window_end.isoformat(),
             "outcome": r.outcome, "final_side": r.final_side, "flips": r.flips, "reads": r.reads or {}} for r in res]
    return {**rc.daily_tally(rows), "day": midnight.date().isoformat(), "since": midnight.isoformat(), "tz": tz,
            "rule": "Graded from the first CALLED signal. A call that flipped at any point counts as wrong, "
                    "even if it flipped back or the new side won. Settled windows only; void windows excluded.",
            "label": "live calls graded against the official settlement (not a backtest)"}
