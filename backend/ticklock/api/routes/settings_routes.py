"""Runtime settings: read, save as a new version, history with diffs, one-click revert."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ticklock import events, hard_rules, settings_help
from ticklock.api.deps import Auth, csrf, db, require_role
from ticklock.api.guards import Confirmed, require_fresh_code
from ticklock.api.state import poke_engine
from ticklock.config_schema import PRESETS, RuntimeSettings
from ticklock.db import models as m
from ticklock.store import current_settings, save_settings, settings_history

router = APIRouter(prefix="/api/settings", tags=["settings"])
admin = require_role("admin")


class SaveIn(Confirmed):
    settings: dict[str, Any]


class RevertIn(Confirmed):
    version: int


def hard_limits() -> dict[str, str | float]:
    return {
        "max_risk_per_trade": str(hard_rules.MAX_RISK_PER_TRADE), "max_kelly_fraction": str(hard_rules.MAX_KELLY_FRACTION),
        "daily_loss_max": str(hard_rules.DAILY_LOSS_LIMIT_MAX), "weekly_loss_max": str(hard_rules.WEEKLY_LOSS_LIMIT_MAX),
        "max_drawdown_max": str(hard_rules.MAX_DRAWDOWN_MAX), "max_exposure_per_coin": str(hard_rules.MAX_EXPOSURE_PER_COIN),
        "max_exposure_per_group": str(hard_rules.MAX_EXPOSURE_PER_GROUP), "max_exposure_total": str(hard_rules.MAX_EXPOSURE_TOTAL),
        "locked_min_confidence": hard_rules.LOCKED_MIN_CONFIDENCE_FLOOR, "locked_min_sigma": hard_rules.LOCKED_MIN_SIGMA_FLOOR,
        "resting_max_wait_s": hard_rules.RESTING_MAX_WAIT_S, "resting_min_seconds_left": hard_rules.RESTING_MIN_SECONDS_LEFT,
        "min_edge_floor": str(hard_rules.MIN_EDGE_FLOOR),
        "live_exits_enabled": "on" if hard_rules.LIVE_EXITS_ENABLED else "off (sells before resolution unverified)",
        "squawk_min_seconds_left": hard_rules.SQUAWK_MIN_SECONDS_LEFT,
        "stop_confirm_min_ms": hard_rules.STOP_CONFIRM_MIN_MS,
        "exit_rest_min_seconds_left": hard_rules.EXIT_REST_MIN_SECONDS_LEFT,
    }


def diff(old: Any, new: Any, path: str = "") -> list[dict[str, Any]]:
    if isinstance(old, dict) and isinstance(new, dict):
        out: list[dict[str, Any]] = []
        for k in sorted(set(old) | set(new)):
            out += diff(old.get(k), new.get(k), f"{path}.{k}" if path else k)
        return out
    return [] if old == new else [{"path": path, "from": old, "to": new}]


def _validate(data: dict[str, Any]) -> RuntimeSettings:
    try:
        return RuntimeSettings.model_validate(data)
    except ValidationError as exc:
        msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:6]]
        raise HTTPException(400, "Settings not saved — " + "; ".join(msgs)) from exc


@router.get("")
async def get_settings_(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    s, ver = await current_settings(session)
    return {"version": ver, "config_hash": s.config_hash(), "settings": s.model_dump(mode="json"),
            "hard_limits": hard_limits(),
            "presets": {k: {"risk": str(v["risk"]), "kelly": str(v["kelly"])} for k, v in PRESETS.items()},
            "help": settings_help.HELP, "groups": settings_help.GROUPS, "bounds": settings_help.bounds(),
            "defaults": RuntimeSettings().model_dump(mode="json")}


@router.put("", dependencies=[Depends(csrf)])
async def put_settings(body: SaveIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    new = _validate(body.settings)
    cur, _ = await current_settings(session)
    changes = diff(cur.model_dump(mode="json"), new.model_dump(mode="json"))
    if not changes:
        raise HTTPException(400, "Nothing changed.")
    ver = await save_settings(session, new, auth.actor, body.reason)
    await session.commit()
    await poke_engine()
    await events.emit("ADMIN", "INFO", f"Settings saved as version {ver}", actor=auth.actor, reason=body.reason,
                      fault=False, data={"changes": changes[:40], "config_hash": new.config_hash()})
    return {"version": ver, "config_hash": new.config_hash(), "changes": changes}


@router.get("/history")
async def history(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    rows = await settings_history(session, 60)
    out = []
    for i, r in enumerate(rows):
        prev = rows[i + 1].data if i + 1 < len(rows) else None
        out.append({"version": r.version, "created_at": r.created_at.isoformat(), "created_by": r.created_by,
                    "reason": r.reason, "config_hash": r.config_hash, "reverted_from": r.reverted_from,
                    "changes": diff(prev, r.data) if prev is not None else []})
    return {"versions": out}


@router.post("/revert", dependencies=[Depends(csrf)])
async def revert(body: RevertIn, auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    await require_fresh_code(auth, body.code)
    row = await session.get(m.SettingsVersion, body.version)
    if row is None:
        raise HTTPException(404, "No such version.")
    target = _validate(row.data)       # still checked against today's hard limits
    ver = await save_settings(session, target, auth.actor, body.reason or f"revert to v{body.version}",
                              reverted_from=body.version)
    await session.commit()
    await poke_engine()
    await events.emit("ADMIN", "INFO", f"Settings reverted to v{body.version} (now v{ver})", actor=auth.actor,
                      reason=body.reason, fault=False)
    return {"version": ver, "config_hash": target.config_hash()}


@router.get("/suggestion")
async def suggestion(auth: Auth = Depends(admin), session: AsyncSession = Depends(db)) -> dict[str, Any]:
    """Threshold suggestions from the latest research run, only when its holdout supports them."""
    run = (await session.execute(select(m.ResearchRun).where(m.ResearchRun.status == "done")
                                 .order_by(desc(m.ResearchRun.id)).limit(1))).scalar_one_or_none()
    sug = ((run.report or {}).get("suggested_settings") if run else None) or None
    if not sug:
        return {"suggestion": None, "based_on": None,
                "why": "No suggestion yet: research suggests changes only after a strategy passes its gates."}
    return {"suggestion": sug.get("settings"), "why": sug.get("why", ""),
            "based_on": f"research run #{run.id}" if run else None}
