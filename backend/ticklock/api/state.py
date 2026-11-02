"""Process-wide resources for the API (and helpers reused by small daemons)."""

from __future__ import annotations

import logging

import redis.asyncio as aioredis

from ticklock import events
from ticklock.db.session import session_scope
from ticklock.settings import get_settings
from ticklock.store import insert_event

log = logging.getLogger(__name__)

_redis: aioredis.Redis | None = None


def redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=3,
                                   socket_connect_timeout=3)
    return _redis


async def db_event_sink(rec: events.EventRecord) -> None:
    try:
        async with session_scope() as s:
            await insert_event(s, rec)
    except Exception as exc:
        log.error("event write failed: %s", exc)
