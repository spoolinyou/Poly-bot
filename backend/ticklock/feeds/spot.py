"""Spot exchange feeds (public WebSockets, no keys).

Used to (1) reconstruct the raw CF Benchmarks RTI between the venue's 1 s prints,
(2) measure lead/lag against the settlement index, and (3) order-flow features.
Defaults are exchanges reachable from US IPs whose terms allow US users and that
are CF Benchmarks constituents: Coinbase, Kraken, Bitstamp, Gemini, Crypto.com.
Binance.US is optional. Binance.com (HTTP 451 from US IPs) and other venues that
bar US persons are never used (no proxies, no VPNs).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Any

import websockets

from ticklock.feeds.base import FeedMonitor
from ticklock.timeutil import now_ms, parse_iso_ms

log = logging.getLogger(__name__)


@dataclass
class SpotQuote:
    exchange: str
    asset: str
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    exchange_ms: int | None
    local_ms: int


@dataclass
class SpotTrade:
    exchange: str
    asset: str
    price: Decimal
    qty: Decimal
    side: str            # taker side: "buy" | "sell"
    exchange_ms: int | None
    local_ms: int


Event = SpotQuote | SpotTrade


def _d(x: Any) -> Decimal | None:
    if x is None or x == "":
        return None
    try:
        return Decimal(str(x))
    except Exception:
        return None


class Adapter:
    name = "base"
    url = ""
    required = False

    def __init__(self, assets: list[str]) -> None:
        self.assets = assets

    def subscribe(self) -> list[dict[str, Any]]:
        return []

    def parse(self, msg: Any, local: int) -> list[Event]:
        return []


class Coinbase(Adapter):
    name, url = "coinbase", "wss://ws-feed.exchange.coinbase.com"
    SYM = {"btc": "BTC-USD", "eth": "ETH-USD", "sol": "SOL-USD", "xrp": "XRP-USD"}

    def subscribe(self) -> list[dict[str, Any]]:
        return [{"type": "subscribe", "product_ids": [self.SYM[a] for a in self.assets if a in self.SYM],
                 "channels": ["ticker", "heartbeat"]}]

    def parse(self, msg: Any, local: int) -> list[Event]:
        if msg.get("type") != "ticker":
            return []
        asset = msg.get("product_id", "").split("-")[0].lower()
        ts = parse_iso_ms(msg.get("time"))
        out: list[Event] = [SpotQuote(self.name, asset, _d(msg.get("best_bid")), _d(msg.get("best_ask")),
                                      _d(msg.get("price")), ts, local)]
        px, qty = _d(msg.get("price")), _d(msg.get("last_size"))
        if px and qty:
            out.append(SpotTrade(self.name, asset, px, qty, "buy" if msg.get("side") == "buy" else "sell", ts, local))
        return out


class Kraken(Adapter):
    name, url = "kraken", "wss://ws.kraken.com/v2"
    SYM = {"btc": "BTC/USD", "eth": "ETH/USD", "sol": "SOL/USD", "xrp": "XRP/USD"}

    def subscribe(self) -> list[dict[str, Any]]:
        syms = [self.SYM[a] for a in self.assets if a in self.SYM]
        return [{"method": "subscribe", "params": {"channel": "ticker", "symbol": syms, "event_trigger": "bbo"}},
                {"method": "subscribe", "params": {"channel": "trade", "symbol": syms}}]

    def parse(self, msg: Any, local: int) -> list[Event]:
        ch, data = msg.get("channel"), msg.get("data") or []
        out: list[Event] = []
        if ch == "ticker":
            for d in data:
                asset = str(d.get("symbol", "")).split("/")[0].lower()
                out.append(SpotQuote(self.name, asset, _d(d.get("bid")), _d(d.get("ask")), _d(d.get("last")),
                                     None, local))
        elif ch == "trade":
            for d in data:
                asset = str(d.get("symbol", "")).split("/")[0].lower()
                px, qty = _d(d.get("price")), _d(d.get("qty"))
                if px and qty:
                    out.append(SpotTrade(self.name, asset, px, qty, str(d.get("side", "buy")),
                                         parse_iso_ms(d.get("timestamp")), local))
        return out


class Bitstamp(Adapter):
    name, url = "bitstamp", "wss://ws.bitstamp.net"
    SYM = {"btc": "btcusd", "eth": "ethusd", "sol": "solusd", "xrp": "xrpusd"}

    def subscribe(self) -> list[dict[str, Any]]:
        return [{"event": "bts:subscribe", "data": {"channel": f"live_trades_{self.SYM[a]}"}}
                for a in self.assets if a in self.SYM]

    def parse(self, msg: Any, local: int) -> list[Event]:
        if msg.get("event") != "trade":
            return []
        d = msg.get("data") or {}
        pair = str(msg.get("channel", "")).replace("live_trades_", "")
        asset = pair[:-3] if pair.endswith("usd") else pair
        px, qty = _d(d.get("price_str") or d.get("price")), _d(d.get("amount_str") or d.get("amount"))
        if not px or not qty:
            return []
        micro = d.get("microtimestamp")
        ts = int(int(micro) / 1000) if micro else None
        side = "buy" if d.get("type") == 0 else "sell"
        return [SpotTrade(self.name, asset, px, qty, side, ts, local),
                SpotQuote(self.name, asset, None, None, px, ts, local)]


class Gemini(Adapter):
    name, url = "gemini", "wss://api.gemini.com/v2/marketdata"
    SYM = {"btc": "BTCUSD", "eth": "ETHUSD", "sol": "SOLUSD", "xrp": "XRPUSD"}

    def __init__(self, assets: list[str]) -> None:
        super().__init__(assets)
        self.books: dict[str, dict[str, dict[Decimal, Decimal]]] = {}
        # best bid / ask kept up to date per change; None = must be found again (the best level left).
        # Scanning the whole book on every message cost ~0.25 ms each on a 5,000-level book (D55).
        self.best: dict[str, dict[str, Decimal | None]] = {}

    def subscribe(self) -> list[dict[str, Any]]:
        # a (re)connection starts with a full snapshot: levels from before it would never be removed
        self.books.clear()
        self.best.clear()
        return [{"type": "subscribe", "subscriptions": [{"name": "l2", "symbols":
                 [self.SYM[a] for a in self.assets if a in self.SYM]}]}]

    def parse(self, msg: Any, local: int) -> list[Event]:
        typ = msg.get("type")
        out: list[Event] = []
        sym = str(msg.get("symbol", ""))
        asset = sym[:-3].lower() if sym.endswith("USD") else sym.lower()
        if typ == "l2_updates":
            book = self.books.setdefault(asset, {"buy": {}, "sell": {}})
            best = self.best.setdefault(asset, {"buy": None, "sell": None})
            for side, px, qty in msg.get("changes") or []:
                p, q = Decimal(px), Decimal(qty)
                levels, top = book[side], best[side]
                if q == 0:
                    if levels.pop(p, None) is not None and p == top:
                        best[side] = None
                else:
                    levels[p] = q
                    if top is not None and (p > top if side == "buy" else p < top):
                        best[side] = p
            if best["buy"] is None and book["buy"]:
                best["buy"] = max(book["buy"])
            if best["sell"] is None and book["sell"]:
                best["sell"] = min(book["sell"])
            bid, ask = best["buy"], best["sell"]
            out.append(SpotQuote(self.name, asset, bid, ask, None, None, local))
            for t in msg.get("trades") or []:
                out.append(self._trade(t, local))
        elif typ == "trade":
            out.append(self._trade(msg, local))
        return out

    def _trade(self, t: dict[str, Any], local: int) -> SpotTrade:
        sym = str(t.get("symbol", ""))
        asset = sym[:-3].lower() if sym.endswith("USD") else sym.lower()
        return SpotTrade(self.name, asset, Decimal(str(t.get("price"))), Decimal(str(t.get("quantity"))),
                         "buy" if t.get("side") == "buy" else "sell", t.get("timestamp"), local)


class CryptoCom(Adapter):
    name, url = "cryptocom", "wss://stream.crypto.com/exchange/v1/market"
    SYM = {"btc": "BTC_USD", "eth": "ETH_USD", "sol": "SOL_USD", "xrp": "XRP_USD"}

    def subscribe(self) -> list[dict[str, Any]]:
        return [{"id": 1, "method": "subscribe",
                 "params": {"channels": [f"ticker.{self.SYM[a]}" for a in self.assets if a in self.SYM]},
                 "nonce": now_ms()}]

    def parse(self, msg: Any, local: int) -> list[Event]:
        if msg.get("method") == "public/heartbeat":
            return []
        res = msg.get("result") or {}
        if res.get("channel") != "ticker":
            return []
        asset = str(res.get("instrument_name", "")).split("_")[0].lower()
        out: list[Event] = []
        for d in res.get("data") or []:
            out.append(SpotQuote(self.name, asset, _d(d.get("b")), _d(d.get("k")), _d(d.get("a")), d.get("t"), local))
        return out


class BinanceUS(Adapter):
    name = "binanceus"
    SYM = {"btc": "btcusd", "eth": "ethusd", "sol": "solusd", "xrp": "xrpusd"}

    @property
    def url(self) -> str:  # type: ignore[override]
        streams = "/".join(f"{self.SYM[a]}@bookTicker" for a in self.assets if a in self.SYM)
        return f"wss://stream.binance.us:9443/stream?streams={streams}"

    def parse(self, msg: Any, local: int) -> list[Event]:
        d = msg.get("data") or {}
        sym = str(d.get("s", "")).lower()
        if not sym:
            return []
        return [SpotQuote(self.name, sym[:-3], _d(d.get("b")), _d(d.get("a")), None, None, local)]


ADAPTERS: dict[str, type[Adapter]] = {
    "coinbase": Coinbase, "kraken": Kraken, "bitstamp": Bitstamp, "gemini": Gemini,
    "cryptocom": CryptoCom, "binanceus": BinanceUS,
}


async def _call(cb: Callable[..., Any] | None, *args: Any) -> None:
    if cb:
        res = cb(*args)
        if asyncio.iscoroutine(res):
            await res


@dataclass
class QuoteState:
    bid: Decimal | None = None
    ask: Decimal | None = None
    last: Decimal | None = None
    local_ms: int = 0

    @property
    def mid(self) -> Decimal | None:
        if self.bid and self.ask and self.ask >= self.bid:
            return (self.bid + self.ask) / 2
        return self.last


@dataclass
class SpotState:
    """Latest quote per (exchange, asset) and a robust composite mid per asset."""

    quotes: dict[tuple[str, str], QuoteState] = field(default_factory=dict)
    flow: dict[tuple[str, str], list[Decimal]] = field(default_factory=dict)   # buy, sell volume this second

    def apply(self, ev: Event) -> None:
        key = (ev.exchange, ev.asset)
        if isinstance(ev, SpotQuote):
            q = self.quotes.setdefault(key, QuoteState())
            if ev.bid is not None:
                q.bid = ev.bid
            if ev.ask is not None:
                q.ask = ev.ask
            if ev.last is not None:
                q.last = ev.last
            q.local_ms = ev.local_ms
        else:
            f = self.flow.setdefault(key, [Decimal(0), Decimal(0)])
            f[0 if ev.side == "buy" else 1] += ev.qty

    def composite(self, asset: str, max_age_ms: int = 3000, at_ms: int | None = None) -> tuple[Decimal | None, int]:
        now = at_ms if at_ms is not None else now_ms()
        mids = [q.mid for (ex, a), q in self.quotes.items()
                if a == asset and q.mid is not None and now - q.local_ms <= max_age_ms]
        if not mids:
            return None, 0
        return Decimal(str(median(mids))), len(mids)

    def take_flow(self) -> dict[tuple[str, str], list[Decimal]]:
        out, self.flow = self.flow, {}
        return out


class SpotFeeds:
    def __init__(self, exchanges: list[str], assets: list[str],
                 on_event: Callable[[Event], Awaitable[None] | None] | None = None) -> None:
        self.adapters = [ADAPTERS[e](assets) for e in exchanges if e in ADAPTERS]
        self.on_event = on_event
        self.state = SpotState()
        self.monitors = {a.name: FeedMonitor(f"spot:{a.name}", expected_interval_ms=5000, required=False)
                         for a in self.adapters}
        self._stop = asyncio.Event()

    async def run(self) -> None:
        await asyncio.gather(*(self._run_one(a) for a in self.adapters))

    def stop(self) -> None:
        self._stop.set()

    async def _run_one(self, ad: Adapter) -> None:
        mon = self.monitors[ad.name]
        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(ad.url, open_timeout=10, ping_interval=20, ping_timeout=20,
                                              max_size=2**24) as ws:
                    for sub in ad.subscribe():
                        await ws.send(json.dumps(sub))
                    mon.connected = True
                    backoff = 1.0
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        local = now_ms()
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if ad.name == "cryptocom" and msg.get("method") == "public/heartbeat":
                            await ws.send(json.dumps({"id": msg.get("id"), "method": "public/respond-heartbeat"}))
                            continue
                        for ev in ad.parse(msg, local) if isinstance(msg, dict) else []:
                            mon.on_update(exchange_ms=ev.exchange_ms, local_ms=local)
                            self.state.apply(ev)
                            await _call(self.on_event, ev)
            except (OSError, websockets.WebSocketException, TimeoutError) as exc:
                log.info("spot %s disconnected: %s", ad.name, exc)
            except Exception:
                log.exception("spot %s crashed", ad.name)
            finally:
                mon.connected = False
            if self._stop.is_set():
                return
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60.0)
