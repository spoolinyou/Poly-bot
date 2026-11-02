"""Health endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text

from ticklock import __version__
from ticklock.api.deps import require_role
from ticklock.api.state import redis
from ticklock.db.session import session_scope
from ticklock.engine.live import KEY_HEARTBEAT, KEY_STATUS
from ticklock.settings import get_settings
from ticklock.timeutil import now_ms

router = APIRouter(tags=["health"])


@router.get("/api/health")
async def health() -> dict[str, Any]:
    """Open endpoint (no origin secrets needed). Says only whether the API is up."""
    return {"ok": True, "service": "ticklock-api", "version": __version__}


@router.get("/api/health/details")
async def details() -> dict[str, Any]:
    """Behind the origin guard: used by '5 · Health check' through the public URL."""
    out: dict[str, Any] = {"ok": True, "commit": get_settings().git_commit, "time_ms": now_ms()}
    try:
        async with session_scope() as s:
            await s.execute(text("select 1"))
        out["database"] = "ok"
    except Exception as exc:
        out["database"], out["ok"] = f"error: {type(exc).__name__}", False
    try:
        hb = await redis().get(KEY_HEARTBEAT)
        status = await redis().get(KEY_STATUS)
        age = None if hb is None else now_ms() - int(hb)
        out["engine_heartbeat_age_ms"] = age
        out["engine"] = "ok" if age is not None and age < 15000 else "stale"
        out["engine_status"] = status
        if out["engine"] != "ok":
            out["ok"] = False
    except Exception as exc:
        out["redis"], out["ok"] = f"error: {type(exc).__name__}", False
    return out


@router.get("/api/admin/health", dependencies=[Depends(require_role("admin"))])
async def admin_health() -> dict[str, Any]:
    return await details()
