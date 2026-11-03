"""Process-wide resources for the API (and helpers reused by small daemons)."""

from __future__ import annotations

import logging

import redis.asyncio as aioredis

from ticklock import events
from ticklock.settings import get_settings

log = logging.getLogger(__name__)

_redis: aioredis.Redis | None = None


def redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=3,
                                   socket_connect_timeout=3)
    return _redis


async def publish(kind: str, data: object) -> None:
    """Push to every dashboard via the WebSocket hub (same channel the Engine uses)."""
    from ticklock.engine.live import CHANNEL, dumps
    await redis().publish(CHANNEL, dumps({"type": kind, "data": data}))


async def db_event_sink(rec: events.EventRecord) -> None:
    from ticklock.eventsink import store_and_notify
    await store_and_notify(rec, publish)


async def poke_engine() -> None:
    """Ask the Engine to reload controls now (it also polls the database every 5 s)."""
    from ticklock.engine.live import CMD_CHANNEL
    try:
        await redis().publish(CMD_CHANNEL, '{"cmd":"reload"}')
    except Exception as exc:
        log.warning("couldn't reach the Engine's command channel (%s); it picks the change up within 5 s", exc)
