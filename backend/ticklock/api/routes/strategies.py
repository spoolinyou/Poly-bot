"""Strategies and research: stages, gate reports, per-mode stats, manual research runs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events
from ticklock.api.deps import Auth, csrf, db, require_role, require_user
from ticklock.api.guards import Confirmed, require_fresh_code
from ticklock.api.state import poke_engine, redis
from ticklock.db import models as m
from ticklock.research import stats as rstats
from ticklock.store import get_control, set_control
from ticklock.strategies import CANDIDATES, RESEARCH_ONLY, live_block_reason

router = APIRouter(tags=["strategies"])
RUN_KEY = "ticklock:research:run"

# Allowed manual moves. Promotion to live needs "eligible", which only the nightly gate grants.
MOVES = {("research", "paper"), ("paper", "research"), ("eligible", "paper"), ("eligible", "live"),
         ("live", "paper"), ("eligible", "research"), ("live", "research")}


class StageIn(Confirmed):
    stage: str


async def _mode_stats(session: AsyncSession, sid: str, mode: str) -> dict[str, Any] | None:
    rows = (await session.execute(select(m.BotTrade.pnl, m.BotTrade.fees, m.BotTrade.slippage).where(
        m.BotTrade.strategy_id == sid, m.BotTrade.mode == mode, m.BotTrade.pnl.is_not(None)))).all()
    if not rows:
        return None
    return rstats.trade_stats([float(r[0] or 0) for r in rows], [float(r[1] or 0) for r in rows],
                              [float(r[2] or 0) for r in rows]).as_dict()


@router.get("/api/strategies")
async def strategies(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = {r.id: r for r in (await session.execute(select(m.Strategy))).scalars().all()}
    out = []
    for spec in CANDIDATES:
        r = rows.get(spec.id)
        out.append({
            "id": spec.id, "name": spec.name, "description": spec.description, "bot": spec.bot,
            "live_blocked": live_block_reason(spec.id),
            "stage": r.status if r else "research", "status_reason": r.status_reason if r else "",
            "research_only": spec.id in RESEARCH_ONLY,
            "stats": (r.stats if r else {}) or {}, "gate_report": (r.gate_report if r else {}) or {},
            "paper": await _mode_stats(session, spec.id, "paper"), "live": await _mode_stats(session, spec.id, "live"),
            "paper_since": r.paper_since.isoformat() if r and r.paper_since else None,
            "live_since": r.live_since.isoformat() if r and r.live_since else None,
            "updated_at": r.updated_at.isoformat() if r else None,
        })
    run = (await session.execute(select(m.ResearchRun).order_by(desc(m.ResearchRun.id)).limit(1))).scalar_one_or_none()
    return {"strategies": out, "running": bool(run and run.status == "running") or bool(await redis().get(RUN_KEY)),
            "last_run": {"id": run.id, "started_at": run.started_at.isoformat(),
                         "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                         "status": run.status, "report": run.report} if run else None}


@router.post("/api/strategies/{sid}/stage", dependencies=[Depends(csrf)])
async def set_stage(sid: str, body: StageIn, auth: Auth = Depends(require_role("admin")),
                    session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    if sid not in {c.id for c in CANDIDATES}:
        raise HTTPException(404, "Unknown strategy.")
    if sid in RESEARCH_ONLY and body.stage != "research":
        raise HTTPException(400, "This strategy is research-only and never trades.")
    row = await session.get(m.Strategy, sid)
    if row is None:
        raise HTTPException(409, "The Engine hasn't registered this strategy yet; try again in a minute.")
    cur = row.status
    if (cur, body.stage) not in MOVES:
        raise HTTPException(400, f"Can't move from {cur} to {body.stage}. Live needs 'eligible', which only the "
                                 "nightly gate check grants.")
    if body.stage == "live":
        blocked = live_block_reason(sid)
        if blocked:
            raise HTTPException(400, blocked[0].upper() + blocked[1:] + ".")
        live = await get_control(session, "live_switch", {"enabled": False})
        if not live.get("enabled"):
            raise HTTPException(400, "Turn the Live switch on (Bot page) before promoting a strategy.")
    stages = await get_control(session, "strategy_stages", {})
    stages[sid] = body.stage
    await set_control(session, "strategy_stages", stages, auth.actor)
    row.status = body.stage
    row.status_reason = f"{'Promoted' if body.stage == 'live' else 'Moved'} by {auth.actor}: {body.reason}".strip(": ")
    now = datetime.now(UTC)
    if body.stage == "paper" and row.paper_since is None:
        row.paper_since = now
    if body.stage == "live":
        row.live_since = now
    await session.commit()
    await poke_engine()
    await events.emit("ADMIN", "CRITICAL" if body.stage == "live" else "INFO",
                      f"Strategy {row.name}: {cur} → {body.stage}", actor=auth.actor, reason=body.reason, fault=False)
    return {"ok": True, "stage": body.stage}


@router.post("/api/research/run", dependencies=[Depends(csrf)])
async def run_research(auth: Auth = Depends(require_role("admin"))) -> dict[str, bool]:
    if not await redis().set(RUN_KEY, auth.actor, ex=3600, nx=True):
        raise HTTPException(409, "A research run is already queued or running.")
    await events.emit("ADMIN", "INFO", "Research run requested from the dashboard", actor=auth.actor, fault=False)
    return {"queued": True}


@router.get("/api/research/runs")
async def research_runs(auth: Auth = Depends(require_user), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.ResearchRun).order_by(desc(m.ResearchRun.id)).limit(30))).scalars().all()
    return {"runs": [{"id": r.id, "started_at": r.started_at.isoformat(), "status": r.status,
                      "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                      "markets": (r.report or {}).get("markets"), "result": (r.report or {}).get("result")} for r in rows]}
