"""Latest live snapshots (the WebSocket pushes updates; these serve first paint)."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ticklock.api.deps import Auth, require_user
from ticklock.api.state import redis
from ticklock.engine.live import KEY_FEEDS, KEY_GRID, KEY_MARKET, KEY_SIGNALS

router = APIRouter(prefix="/api/live", tags=["live"])


async def _get(key: str) -> Any:
    raw = await redis().get(key)
    return json.loads(raw)["data"] if raw else None


@router.get("/grid")
async def grid(auth: Auth = Depends(require_user)) -> dict[str, Any]:
    from ticklock.api.entitlements import delay_grid
    data = await _get(KEY_GRID) or {"markets": [], "ts": None}
    return await delay_grid(auth, data)


@router.get("/feeds")
async def feeds(auth: Auth = Depends(require_user)) -> dict[str, Any]:
    return await _get(KEY_FEEDS) or {"feeds": []}


@router.get("/market/{slug}")
async def market(slug: str, auth: Auth = Depends(require_user)) -> dict[str, Any]:
    data = await _get(KEY_MARKET.format(slug=slug))
    if data is None:
        raise HTTPException(404, "No live data for that market (it may have settled).")
    return data


@router.get("/signals")
async def signals(auth: Auth = Depends(require_user)) -> dict[str, Any]:
    """The newest signal-feed entries (calls as they are made, flips, locks, results), so the feed
    is full on a page load. A delayed (free-plan) viewer gets only entries older than the delay."""
    from ticklock.api.entitlements import is_live_viewer, paid_settings
    items = await _get(KEY_SIGNALS) or []
    paid, delay = await paid_settings()
    if not is_live_viewer(auth, paid):
        cutoff = int(time.time() * 1000) - delay * 1000
        items = [i for i in items if (i.get("at") or 0) <= cutoff]
    return {"items": items}
