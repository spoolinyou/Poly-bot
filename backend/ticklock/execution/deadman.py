"""Dead-man switch (hard rule): if the Engine's heartbeat is lost, cancel all open
orders on the venue. Runs as its own container so it survives an Engine crash.

The venue's Retail API documents no exchange-side heartbeat cancel (UNVERIFIED,
market-mechanics §5), so TickLock implements its own with POST /v1/orders/open/cancel.
"""

from __future__ import annotations

import asyncio
import logging

import redis.asyncio as aioredis

from ticklock import events, hard_rules
from ticklock.engine.live import KEY_HEARTBEAT
from ticklock.settings import get_settings
from ticklock.timeutil import now_ms
from ticklock.venue.auth import VenueSigner
from ticklock.venue.client import VenueClient, VenueError

log = logging.getLogger("ticklock.deadman")


class DeadMan:
    def __init__(self, redis_url: str, client: VenueClient | None, timeout_s: int = hard_rules.HEARTBEAT_TIMEOUT_S):
        self.redis = aioredis.from_url(redis_url, decode_responses=True, socket_timeout=2)
        self.client = client
        self.timeout_ms = timeout_s * 1000
        self.tripped = False

    async def live_switch_on(self) -> bool:
        """Bot orders can only exist while the Live switch is on. The trading account is
        dedicated to the bot (hard rule), so cancel-all then only touches bot orders."""
        try:
            from ticklock.db.session import session_scope
            from ticklock.store import get_control
            async with session_scope() as s:
                ctl = await get_control(s, "live_switch", {"enabled": False})
            return bool(ctl.get("enabled"))
        except Exception as exc:
            log.warning("couldn't read the live switch (%s): assuming ON for safety", exc)
            return True

    async def heartbeat_age_ms(self) -> int | None:
        raw = await self.redis.get(KEY_HEARTBEAT)
        return None if raw is None else now_ms() - int(raw)

    async def check_once(self) -> str:
        try:
            age = await self.heartbeat_age_ms()
        except Exception as exc:
            log.warning("redis unreachable: %s", exc)
            age = None
        lost = age is None or age > self.timeout_ms
        if lost and not self.tripped:
            self.tripped = True
            canceled: object = "no venue keys (paper only)"
            live_on = await self.live_switch_on()
            if not live_on:
                canceled = "live switch off: the bot can't have orders on the venue, nothing to cancel"
            elif self.client is not None and self.client.has_keys:
                try:
                    resp = await self.client.cancel_all()
                    canceled = len(resp.get("canceledOrderIds") or [])
                except VenueError as exc:
                    canceled = f"cancel failed: {exc}"
            await events.emit("RISK", "CRITICAL" if live_on else "WARN",
                              "Dead-man switch: Engine heartbeat lost — canceled all open orders" if live_on else
                              "Engine heartbeat lost (paper mode: no venue orders to cancel)",
                              reason=f"no heartbeat for {'∞' if age is None else round(age / 1000, 1)} s",
                              data={"canceled": canceled},
                              fix="The Engine restarts automatically; if not, run '2 · Deploy backend'.")
            return "tripped"
        if not lost and self.tripped:
            self.tripped = False
            await events.emit("RISK", "INFO", "Dead-man switch reset: Engine heartbeat is back", fault=False)
            return "reset"
        return "lost" if lost else "ok"


async def main() -> None:
    events.configure_logging()
    s = get_settings()
    client = None
    if s.has_venue_keys and s.polymarket_key_id and s.polymarket_secret_key:
        client = VenueClient(s.venue_gateway_base, s.venue_api_base,
                             VenueSigner(s.polymarket_key_id.get_secret_value(), s.polymarket_secret_key.get_secret_value()))
        events.register_secret_values(s.polymarket_key_id.get_secret_value(), s.polymarket_secret_key.get_secret_value())
    from ticklock.api.state import db_event_sink
    events.register_sink(db_event_sink)
    dm = DeadMan(s.redis_url, client)
    await asyncio.sleep(30)   # let the Engine start before judging its heartbeat
    while True:
        await dm.check_once()
        await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
