"""Finding what freezes the API (D51). The API is one process with one event loop: a request that does
heavy work without awaiting stops every other request, which the E2E tests saw as /api/auth/me not
answering for up to a minute (2026-11-27). This records, as events the health check prints:

- slow requests: method, path and duration, for any request over SLOW_S;
- loop stalls: when the loop didn't run for over STALL_S, which requests were in flight then.

Both are rate-limited so a bad minute can't flood the event log.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ticklock import events

log = logging.getLogger("ticklock.api")

SLOW_S = 3.0
STALL_S = 1.0
TICK_S = 0.25
_SLOW_EVERY_S = 600.0        # one slow-request event per path per 10 minutes
_STALL_EVERY_S = 60.0

inflight: dict[int, tuple[str, float]] = {}       # request id -> ("GET /api/...", monotonic start)
_last_slow: dict[str, float] = {}
_last_stall = 0.0


def started(key: int, what: str) -> None:
    inflight[key] = (what, time.monotonic())


async def finished(key: int) -> None:
    what, t0 = inflight.pop(key, ("?", time.monotonic()))
    dt = time.monotonic() - t0
    if dt >= SLOW_S and time.monotonic() - _last_slow.get(what, -1e9) >= _SLOW_EVERY_S:
        _last_slow[what] = time.monotonic()
        await events.emit("SYSTEM", "WARN", f"API slow request: {what} took {dt:.1f} s", fault=False,
                          data={"path": what, "seconds": round(dt, 2)})


async def stall_found(lag: float, now: float) -> dict[str, Any] | None:
    """Called by the watchdog after a stall: what was running when the loop stopped."""
    global _last_stall
    if lag < STALL_S or now - _last_stall < _STALL_EVERY_S:
        return None
    _last_stall = now
    running = sorted(((what, round(now - t0, 1)) for what, t0 in inflight.values()), key=lambda x: -x[1])[:8]
    data = {"stall_s": round(lag, 2), "in_flight": [f"{w} ({s} s)" for w, s in running]}
    await events.emit("SYSTEM", "WARN", f"API event loop blocked for {lag:.1f} s", fault=False, data=data)
    return data


async def watchdog() -> None:
    while True:
        t0 = time.monotonic()
        await asyncio.sleep(TICK_S)
        now = time.monotonic()
        try:
            await stall_found(now - t0 - TICK_S, now)
        except Exception:                      # watching must never take the API down
            log.exception("API watchdog")
