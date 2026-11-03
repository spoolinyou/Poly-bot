"""Settlement-index feed: the venue's own 1-second series (GET /v1/asset-prices/history).

For crypto assets each 1 s value is the rolling 60-second average of the CF Benchmarks
RTI (BRTI, ETHUSD_RTI, …); stamped prices equal the value at T−1 (verified 24/24,
2026-11-02). Polled twice a second; one request covers every asset.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from decimal import Decimal

from ticklock.feeds.base import FeedMonitor
from ticklock.timeutil import now_ms
from ticklock.venue.client import VenueClient, VenueError
from ticklock.venue.models import IndexPoint, parse_index_series

log = logging.getLogger(__name__)

OnPoint = Callable[[IndexPoint, int], Awaitable[None] | None]


class IndexHistory:
    """Rolling in-memory history of the 1 s series per asset (last ~2 hours)."""

    def __init__(self, keep_s: int = 7200) -> None:
        self.keep_s = keep_s
        self.points: dict[str, deque[IndexPoint]] = {}

    def add(self, p: IndexPoint) -> bool:
        dq = self.points.setdefault(p.asset, deque(maxlen=self.keep_s))
        if dq and p.second <= dq[-1].second:
            return False
        dq.append(p)
        return True

    def last(self, asset: str) -> IndexPoint | None:
        dq = self.points.get(asset)
        return dq[-1] if dq else None

    def at(self, asset: str, second: int) -> Decimal | None:
        dq = self.points.get(asset)
        if not dq:
            return None
        # points are dense (one per second) except for venue gaps; search from the right
        for p in reversed(dq):
            if p.second == second:
                return p.value
            if p.second < second:
                return None
        return None

    def series(self, asset: str, since_second: int) -> list[IndexPoint]:
        dq = self.points.get(asset)
        if not dq:
            return []
        return [p for p in dq if p.second >= since_second]


class IndexFeed:
    def __init__(self, client: VenueClient, assets: list[str], on_point: OnPoint | None = None,
                 history: IndexHistory | None = None, poll_ms: int = 500) -> None:
        self.client = client
        self.assets = list(assets)
        self.on_point = on_point
        self.history = history or IndexHistory()
        self.poll_ms = poll_ms
        self.monitors = {a: FeedMonitor(f"index:{a}", expected_interval_ms=1000) for a in self.assets}
        self._stop = asyncio.Event()

    def set_assets(self, assets: list[str]) -> None:
        for a in assets:
            if a not in self.monitors:
                self.monitors[a] = FeedMonitor(f"index:{a}", expected_interval_ms=1000)
        self.assets = sorted(set(assets))

    async def backfill(self, seconds: int = 3600) -> int:
        """Load recent history (≤ 3600 candles per request) so models start warm."""
        added = 0
        now_s = now_ms() // 1000
        try:
            data = await self.client.index_history(self.assets, now_s - seconds, 0)
        except VenueError as exc:
            log.warning("index backfill failed: %s", exc)
            return 0
        received = now_ms()
        for pts in parse_index_series(data).values():
            for p in pts:
                if self.history.add(p):
                    added += 1
                    if self.on_point:   # warms volatility/basis estimators and fills recording gaps
                        res = self.on_point(p, received)
                        if asyncio.iscoroutine(res):
                            await res
        return added

    async def poll_once(self) -> int:
        if not self.assets:
            return 0
        local = now_ms()
        lasts = [self.history.last(a) for a in self.assets]
        since = min((p.second if p is not None else local // 1000 - 30) for p in lasts) - 2
        data = await self.client.index_history(self.assets, since, 0)
        received = now_ms()
        new = 0
        for asset, pts in parse_index_series(data).items():
            mon = self.monitors.get(asset)
            if mon:
                mon.connected = True
            for p in pts:
                if self.history.add(p):
                    new += 1
                    if mon:
                        # value for second s is final at the end of that second
                        mon.on_update(exchange_ms=(p.second + 1) * 1000, local_ms=received)
                    if self.on_point:
                        res = self.on_point(p, received)
                        if asyncio.iscoroutine(res):
                            await res
        return new

    async def run(self) -> None:
        await self.backfill()
        while not self._stop.is_set():
            started = now_ms()
            try:
                await self.poll_once()
            except VenueError as exc:
                for m in self.monitors.values():
                    m.connected = False
                log.warning("index poll failed: %s", exc)
            except Exception:
                log.exception("index poll crashed")
            delay = max(0.05, (self.poll_ms - (now_ms() - started)) / 1000)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()
