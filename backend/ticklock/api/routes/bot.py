"""Bot controls: kill switch, Live switch, breaker reset, orders and trades (admin + fresh 2FA)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events
from ticklock.api.deps import Auth, csrf, db, require_role
from ticklock.api.guards import Confirmed, require_fresh_code
from ticklock.api.state import poke_engine, redis
from ticklock.db import models as m
from ticklock.engine.live import KEY_BOT, KEY_HEARTBEAT, KEY_STATUS
from ticklock.settings import get_settings
from ticklock.store import get_control, set_control
from ticklock.timeutil import now_ms

router = APIRouter(prefix="/api/bot", tags=["bot"])
admin = require_role("admin")


class KillIn(Confirmed):
    on: bool


class LiveIn(Confirmed):
    enabled: bool


async def _redis_json(key: str) -> Any:
    raw = await redis().get(key)
    return json.loads(raw) if raw else None


async def engine_state() -> dict[str, Any]:
    hb = await redis().get(KEY_HEARTBEAT)
    status = await _redis_json(KEY_STATUS)
    return {"heartbeat_age_ms": (now_ms() - int(hb)) if hb else None, "status": status}


async def live_checklist(session: AsyncSession, snapshot: dict[str, Any] | None, kill_on: bool,
                         engine: dict[str, Any]) -> list[dict[str, Any]]:
    s = get_settings()
    ready = (await session.execute(select(func.count()).select_from(m.Strategy).where(
        m.Strategy.status.in_(("eligible", "live"))))).scalar_one()
    since = datetime.now(UTC) - timedelta(days=1)
    mismatches = (await session.execute(select(func.count()).select_from(m.Market).where(
        m.Market.convention_check == "mismatch", m.Market.updated_at >= since))).scalar_one()
    convention = (snapshot or {}).get("no_side_convention", "unknown")
    hb = engine.get("heartbeat_age_ms")
    return [
        {"item": "Venue API keys stored", "ok": s.has_venue_keys,
         "detail": "in the server's protected environment" if s.has_venue_keys else "add POLYMARKET_KEY_ID and POLYMARKET_SECRET_KEY, then run '2 · Deploy backend'"},
        {"item": "Engine running", "ok": hb is not None and hb < 10_000, "detail": "heartbeat missing" if hb is None else f"heartbeat {hb / 1000:.1f} s ago"},
        {"item": "Kill switch off", "ok": not kill_on, "detail": "restart trading first" if kill_on else "ok"},
        {"item": "A strategy passed every gate", "ok": ready > 0,
         "detail": f"{ready} eligible or live" if ready else "none yet: strategies need the backtest gate, 2+ weeks and 200 paper trades"},
        {"item": "NO-side order format verified", "ok": convention in ("yes_terms", "no_terms"),
         "detail": f"checked with an order preview: {convention}" if convention != "unknown" else "runs automatically once keys are stored (preview only, never an order)"},
        {"item": "Settlement rule self-check clean (24 h)", "ok": mismatches == 0,
         "detail": "every graded market matched our reading of the rule" if mismatches == 0 else f"{mismatches} mismatch(es): trading would be unsafe"},
    ]


@router.get("")
async def bot(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    snap = await _redis_json(KEY_BOT)
    snapshot = snap["data"] if snap else None
    kill = await get_control(session, "kill_switch", {"on": False})
    live = await get_control(session, "live_switch", {"enabled": False})
    eng = await engine_state()
    return {"snapshot": snapshot, "engine": eng,
            "controls": {"kill_switch": kill, "live_switch": live},
            "live_checklist": await live_checklist(session, snapshot, bool(kill.get("on")), eng)}


@router.post("/kill", dependencies=[Depends(csrf)])
async def kill(body: KillIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    value = {"on": body.on, "reason": body.reason or ("stopped from the dashboard" if body.on else "restarted"),
             "by": auth.actor, "at": datetime.now(UTC).isoformat()}
    await set_control(session, "kill_switch", value, auth.actor)
    await session.commit()
    await poke_engine()
    canceled: object = "engine cancels on its next tick"
    if body.on:
        # Belt and braces: cancel here too, so the kill switch works even if the Engine is down.
        s = get_settings()
        if s.has_venue_keys and s.polymarket_key_id and s.polymarket_secret_key:
            from ticklock.venue.auth import VenueSigner
            from ticklock.venue.client import VenueClient, VenueError
            client = VenueClient(s.venue_gateway_base, s.venue_api_base,
                                 VenueSigner(s.polymarket_key_id.get_secret_value(), s.polymarket_secret_key.get_secret_value()))
            try:
                resp = await client.cancel_all()
                canceled = len(resp.get("canceledOrderIds") or [])
            except VenueError as exc:
                canceled = f"cancel from the API failed ({exc}); the Engine and dead-man switch also cancel"
            finally:
                await client.close()
    await events.emit("RISK", "CRITICAL" if body.on else "WARN",
                      "Kill switch ON from the dashboard" if body.on else "Kill switch OFF: trading restarted",
                      actor=auth.actor, reason=value["reason"], data={"canceled": canceled}, fault=False)
    return {"ok": True, "kill_switch": value, "canceled": canceled}


@router.post("/live", dependencies=[Depends(csrf)])
async def live_switch(body: LiveIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    if body.enabled:
        snap = await _redis_json(KEY_BOT)
        kill_on = bool((await get_control(session, "kill_switch", {"on": False})).get("on"))
        checks = await live_checklist(session, snap["data"] if snap else None, kill_on, await engine_state())
        missing = [c["item"] for c in checks if not c["ok"]]
        if missing:
            raise HTTPException(400, "Live trading can't start yet: " + "; ".join(missing))
    value = {"enabled": body.enabled, "by": auth.actor, "at": datetime.now(UTC).isoformat(), "reason": body.reason}
    await set_control(session, "live_switch", value, auth.actor)
    await session.commit()
    await poke_engine()
    await events.emit("RISK", "CRITICAL" if body.enabled else "WARN",
                      "Live switch ON: real-money trading allowed for promoted strategies" if body.enabled
                      else "Live switch OFF: paper only", actor=auth.actor, reason=body.reason, fault=False)
    return {"ok": True, "live_switch": value}


@router.post("/breakers/reset", dependencies=[Depends(csrf)])
async def reset_breakers(body: Confirmed, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, bool]:
    await require_fresh_code(auth, body.code)
    await set_control(session, "breakers_reset", {"at_ms": now_ms(), "by": auth.actor, "reason": body.reason}, auth.actor)
    await session.commit()
    await poke_engine()
    return {"ok": True}


@router.get("/orders")
async def orders(mode: str = Query("paper", pattern="^(paper|live)$"), limit: int = Query(100, ge=1, le=500),
                 auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = (await session.execute(select(m.Order).where(m.Order.mode == mode).order_by(desc(m.Order.created_at))
                                  .limit(limit))).scalars().all()
    return {"orders": [{"id": o.id, "created_at": o.created_at.isoformat(), "mode": o.mode, "slug": o.slug, "side": o.side,
                        "intent": o.intent, "limit_price": str(o.limit_price), "qty": str(o.qty), "filled_qty": str(o.filled_qty),
                        "status": o.status, "strategy_id": o.strategy_id, "reason": o.reason} for o in rows]}


def trade_out(t: m.BotTrade) -> dict[str, Any]:
    return {"id": t.id, "mode": t.mode, "slug": t.slug, "asset": t.asset, "horizon": t.horizon, "side": t.side,
            "qty": str(t.qty), "avg_cost": str(t.avg_cost), "fees": str(t.fees), "slippage": str(t.slippage),
            "outcome": t.outcome, "pnl": str(t.pnl) if t.pnl is not None else None, "strategy_id": t.strategy_id,
            "state_at_entry": t.state_at_entry, "opened_at": t.opened_at.isoformat(),
            "closed_at": t.closed_at.isoformat() if t.closed_at else None, "exit_reason": t.exit_reason}


@router.get("/trades")
async def trades(mode: str = Query("paper", pattern="^(paper|live)$"), strategy: str = "",
                 limit: int = Query(100, ge=1, le=500), auth: Auth = Depends(admin),
                 session: AsyncSession = Depends(db)) -> dict[str, Any]:
    q = select(m.BotTrade).where(m.BotTrade.mode == mode)
    if strategy:
        q = q.where(m.BotTrade.strategy_id == strategy)
    rows = (await session.execute(q.order_by(desc(m.BotTrade.opened_at)).limit(limit))).scalars().all()
    return {"trades": [trade_out(t) for t in rows]}
