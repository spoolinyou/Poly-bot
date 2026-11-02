"""Polymarket US order books and trades.

With an API key: the authenticated Markets WebSocket (wss://api.polymarket.us/v1/ws/markets),
SUBSCRIPTION_TYPE_MARKET_DATA (full book + stats) and SUBSCRIPTION_TYPE_TRADE, at most
100 markets per subscription (docs, checked 2026-11-02). Without a key: REST polling
of the public gateway's /book endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

import websockets

from ticklock.feeds.base import FeedMonitor
from ticklock.timeutil import now_ms
from ticklock.venue.auth import VenueSigner
from ticklock.venue.client import VenueClient, VenueError
from ticklock.venue.models import Book, Trade, parse_book, parse_trade

log = logging.getLogger(__name__)

OnBook = Callable[[Book], Awaitable[None] | None]
OnTrade = Callable[[Trade], Awaitable[None] | None]


async def _call(cb: Callable[..., Any] | None, *args: Any) -> None:
    if cb is None:
        return
    res = cb(*args)
    if asyncio.iscoroutine(res):
        await res


class VenueMarketFeed:
    WS_PATH = "/v1/ws/markets"

    def __init__(self, client: VenueClient, signer: VenueSigner | None, on_book: OnBook | None = None,
                 on_trade: OnTrade | None = None, ws_base: str = "wss://api.polymarket.us",
                 rest_poll_s: float = 2.0) -> None:
        self.client, self.signer = client, signer
        self.on_book, self.on_trade = on_book, on_trade
        self.ws_base = ws_base
        self.rest_poll_s = rest_poll_s
        self.slugs: set[str] = set()
        self._subscribed: dict[str, list[str]] = {}   # request id -> slugs
        self._changed = asyncio.Event()
        self._stop = asyncio.Event()
        # Connection liveness: heartbeats or data must keep arriving.
        self.monitor = FeedMonitor("venue:markets", expected_interval_ms=5000)
        self.mode = "ws" if signer else "rest"
        self.last_heartbeat_ms: int | None = None
        self.heartbeat_interval_ms: float | None = None

    def set_markets(self, slugs: list[str]) -> None:
        new = set(slugs)
        if new != self.slugs:
            self.slugs = new
            self._changed.set()

    async def run(self) -> None:
        while not self._stop.is_set():
            if self.signer:
                await self._run_ws()
            else:
                await self._run_rest()

    def stop(self) -> None:
        self._stop.set()
        self._changed.set()

    # ------------------------------------------------------------------ websocket
    async def _subscribe(self, ws: Any, slugs: list[str]) -> None:
        for i in range(0, len(slugs), 100):
            chunk = slugs[i:i + 100]
            for kind in ("SUBSCRIPTION_TYPE_MARKET_DATA", "SUBSCRIPTION_TYPE_TRADE"):
                rid = f"{kind[18:].lower()}-{now_ms()}-{random.randint(0, 9999)}"
                await ws.send(json.dumps({"subscribe": {"requestId": rid, "subscriptionType": kind,
                                                        "marketSlugs": chunk}}))
                self._subscribed[rid] = chunk

    async def _resubscribe(self, ws: Any) -> None:
        for rid in list(self._subscribed):
            await ws.send(json.dumps({"unsubscribe": {"requestId": rid}}))
        self._subscribed.clear()
        if self.slugs:
            await self._subscribe(ws, sorted(self.slugs))

    async def _run_ws(self) -> None:
        backoff = 1.0
        assert self.signer is not None
        while not self._stop.is_set():
            headers = self.signer.headers("GET", self.WS_PATH)
            try:
                async with websockets.connect(self.ws_base + self.WS_PATH, additional_headers=headers,
                                              open_timeout=10, ping_interval=20, ping_timeout=20,
                                              max_size=2**23) as ws:
                    self.monitor.connected = True
                    self._subscribed.clear()
                    if self.slugs:
                        await self._subscribe(ws, sorted(self.slugs))
                    self._changed.clear()
                    backoff = 1.0
                    while not self._stop.is_set():
                        recv = asyncio.ensure_future(ws.recv())
                        changed = asyncio.ensure_future(self._changed.wait())
                        done, _ = await asyncio.wait({recv, changed}, timeout=30,
                                                     return_when=asyncio.FIRST_COMPLETED)
                        if changed in done:
                            self._changed.clear()
                            await self._resubscribe(ws)
                        else:
                            changed.cancel()
                        if recv in done:
                            await self._handle(recv.result())
                        else:
                            recv.cancel()
                            if not done:
                                log.warning("venue ws silent for 30 s; reconnecting")
                                break
            except (OSError, websockets.WebSocketException, TimeoutError) as exc:
                log.warning("venue ws error: %s", exc)
            finally:
                self.monitor.connected = False
            if self._stop.is_set():
                return
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 30.0)

    async def _handle(self, raw: str | bytes) -> None:
        local = now_ms()
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if "heartbeat" in msg:
            if self.last_heartbeat_ms is not None:
                gap = local - self.last_heartbeat_ms
                self.heartbeat_interval_ms = gap if self.heartbeat_interval_ms is None else \
                    0.8 * self.heartbeat_interval_ms + 0.2 * gap
                self.monitor.expected_interval_ms = int(max(1000, min(30000, self.heartbeat_interval_ms)))
            self.last_heartbeat_ms = local
            self.monitor.on_update(local_ms=local)
            return
        if "error" in msg:
            log.warning("venue ws subscription error: %s", str(msg.get("error"))[:200])
            return
        if "marketData" in msg:
            book = parse_book(msg, local)
            self.monitor.on_update(exchange_ms=book.exchange_ms, local_ms=local)
            await _call(self.on_book, book)
        elif "trade" in msg:
            trade = parse_trade(msg, local)
            self.monitor.on_update(exchange_ms=trade.exchange_ms if trade else None, local_ms=local)
            if trade:
                await _call(self.on_trade, trade)

    # ------------------------------------------------------------------ REST fallback
    async def _run_rest(self) -> None:
        self.monitor.expected_interval_ms = int(self.rest_poll_s * 1000)
        while not self._stop.is_set():
            started = now_ms()
            for slug in sorted(self.slugs):
                try:
                    book = await self.client.get_book(slug)
                    self.monitor.connected = True
                    self.monitor.on_update(exchange_ms=book.exchange_ms, local_ms=book.local_ms)
                    await _call(self.on_book, book)
                except VenueError as exc:
                    log.debug("book poll %s failed: %s", slug, exc)
            elapsed = (now_ms() - started) / 1000
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=max(0.1, self.rest_poll_s - elapsed))
            except TimeoutError:
                pass
