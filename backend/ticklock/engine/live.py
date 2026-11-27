"""Live state bus: the Engine publishes, the API relays to browsers over WebSocket.

Redis keys hold the latest snapshot (so a fresh page load is instant) and the
pub/sub channel carries every update. The dashboard's delay never slows the bot:
publishing is fire-and-forget on its own task.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

import redis.asyncio as aioredis

log = logging.getLogger(__name__)

CHANNEL = "ticklock:pub"
CMD_CHANNEL = "ticklock:cmd"
KEY_GRID = "ticklock:live:grid"
KEY_FEEDS = "ticklock:live:feeds"
KEY_BOT = "ticklock:live:bot"
KEY_MARKET = "ticklock:live:market:{slug}"
KEY_SIGNALS = "ticklock:live:signals"     # the newest signal-feed entries, for a page load (D37)
KEY_HEARTBEAT = "ticklock:engine:heartbeat"
KEY_STATUS = "ticklock:engine:status"
KEY_FAIR_SERIES = "ticklock:fv:{slug}"     # list of "[ms, p_up, mid, algos_p_up]", one per second, for the market charts
FAIR_SERIES_MAX = 5000


def _default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    return str(o)


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=_default, separators=(",", ":"))


class LiveBus:
    def __init__(self, url: str) -> None:
        self.redis = aioredis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)
        self.errors = 0

    async def publish(self, kind: str, data: Any, key: str | None = None, ttl_s: int = 120) -> None:
        msg = dumps({"type": kind, "data": data})
        try:
            pipe = self.redis.pipeline()
            if key:
                pipe.set(key, msg, ex=ttl_s)
            pipe.publish(CHANNEL, msg)
            await pipe.execute()
        except Exception as exc:  # Redis down must never stop trading logic
            self.errors += 1
            if self.errors % 50 == 1:
                log.warning("live bus publish failed: %s", exc)

    async def heartbeat(self, now_ms: int, status: dict[str, Any]) -> None:
        try:
            pipe = self.redis.pipeline()
            pipe.set(KEY_HEARTBEAT, str(now_ms), ex=60)
            pipe.set(KEY_STATUS, dumps(status), ex=60)
            await pipe.execute()
        except Exception as exc:
            self.errors += 1
            if self.errors % 50 == 1:
                log.warning("heartbeat write failed: %s", exc)

    async def append_series(self, points: dict[str, list[Any]]) -> None:
        """One fair-value point per market per second (kept 2 h) so charts survive page reloads."""
        if not points:
            return
        try:
            pipe = self.redis.pipeline()
            for slug, pt in points.items():
                key = KEY_FAIR_SERIES.format(slug=slug)
                pipe.rpush(key, dumps(pt))
                pipe.ltrim(key, -FAIR_SERIES_MAX, -1)
                pipe.expire(key, 7200)
            await pipe.execute()
        except Exception as exc:
            self.errors += 1
            if self.errors % 50 == 1:
                log.warning("series append failed: %s", exc)

    async def get(self, key: str) -> Any:
        raw = await self.redis.get(key)
        return json.loads(raw) if raw else None

    async def close(self) -> None:
        await self.redis.aclose()
