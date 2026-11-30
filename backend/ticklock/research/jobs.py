"""Runs the dashboard's queued backtests inside the research container (one at a time)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update

from ticklock.config_schema import RuntimeSettings
from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.research import quick
from ticklock.research.dataset import load_markets
from ticklock.store import current_settings, get_control

log = logging.getLogger("ticklock.research")


def changed_paths(a: Any, b: Any, prefix: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += changed_paths(a.get(k), b.get(k), f"{prefix}.{k}" if prefix else k)
        return out
    return [] if a == b else [prefix]


async def recover_stale(max_age: timedelta = timedelta(hours=1)) -> None:
    """A job left 'running' by a restarted container is marked failed so it doesn't block the queue."""
    async with session_scope() as s:
        await s.execute(update(m.BacktestJob).where(
            m.BacktestJob.status == "running", m.BacktestJob.started_at < datetime.now(UTC) - max_age
        ).values(status="failed", error="interrupted (the research container restarted)", finished_at=datetime.now(UTC)))


async def run_next() -> bool:
    """Run the oldest queued job, if any. Returns True when a job ran."""
    async with session_scope() as s:
        job = (await s.execute(select(m.BacktestJob).where(m.BacktestJob.status == "queued")
                               .order_by(m.BacktestJob.created_at).limit(1).with_for_update(skip_locked=True))
               ).scalars().first()
        if job is None:
            return False
        job.status, job.started_at = "running", datetime.now(UTC)
        job_id, params = job.id, dict(job.params or {})
        current, _ = await current_settings(s)
        cal = (await get_control(s, "calibration", {})).get("points")
    try:
        candidate = RuntimeSettings.model_validate(params["settings"]) if params.get("settings") else current
        horizons = tuple(h for h in (params.get("horizons") or sorted(set(current.windows) | set(candidate.windows))))
        if params.get("kind") == "squawk":
            result = await squawk_job(candidate, params, cal)
        else:
            result = await _crackerbot_job(params, current, candidate, cal, horizons)
        status, error = "done", ""
    except Exception as exc:          # report it on the page; the queue keeps going
        log.exception("backtest job %s failed", job_id)
        result, status, error = {}, "failed", f"{type(exc).__name__}: {exc}"[:500]
    async with session_scope() as s:
        await s.execute(update(m.BacktestJob).where(m.BacktestJob.id == job_id).values(
            status=status, error=error, result=_jsonable(result), finished_at=datetime.now(UTC)))
    return True


async def _crackerbot_job(params: dict[str, Any], current: RuntimeSettings, candidate: RuntimeSettings,
                          cal: Any, horizons: tuple[str, ...]) -> dict[str, Any]:
    markets = await load_markets(days=int(params.get("days") or 7), horizons=horizons)
    if params.get("kind") == "sweep":
        result = await asyncio.to_thread(quick.sweep, markets, current, cal)
    else:
        changed = changed_paths(current.model_dump(mode="json"), candidate.model_dump(mode="json"))
        result = await asyncio.to_thread(quick.compare, markets, current, candidate, cal, changed)
    return result


async def squawk_job(settings: RuntimeSettings, params: dict[str, Any], cal: Any) -> dict[str, Any]:
    """SquawkBot backtest from the dashboard (D63): the simulator on the recorded books, plus CrackerBot's
    strategies on the same markets for the side-by-side (CrackerBot at its fixed $5 stake, all markets)."""
    from ticklock.model.calibration import Calibrator
    from ticklock.research import squawk_sim

    def day(v: str | None, end: bool) -> datetime | None:
        if not v:
            return None
        d = datetime.fromisoformat(v).replace(tzinfo=UTC)
        return d + timedelta(days=1) if end else d
    days = int(params.get("days") or 7)
    rep = await squawk_sim.run(settings, days=days, date_from=day(params.get("date_from"), False),
                               date_to=day(params.get("date_to"), True), horizons=params.get("horizons"),
                               conservative=bool(params.get("conservative", True)))
    slugs = set(rep.pop("slugs", []))
    side: dict[str, Any] = {"note": "CrackerBot strategies on the same settled markets (its own backtester, $5 per "
                                    "trade, all of these markets — compare with SquawkBot's 'all markets' row)"}
    if slugs:
        mk = [x for x in await load_markets(days=days, horizons=tuple(rep.get("windows") or ("15m",)))
              if x.slug in slugs]
        calib = Calibrator.from_points(cal) if cal else Calibrator.identity()
        res = await asyncio.to_thread(quick.run_side, mk[-quick.MAX_MARKETS:], settings, calib)
        side.update({"markets": len(mk), "strategies": res["strategies"]})
    rep["crackerbot_same_markets"] = side
    return rep


def _jsonable(x: Any) -> Any:
    from decimal import Decimal
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_jsonable(v) for v in x]
    if isinstance(x, Decimal):
        return float(x)
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    return x
