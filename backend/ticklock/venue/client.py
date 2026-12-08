"""Polymarket US Retail API client (built from the docs; no third-party bot code).

* Public gateway (no key): markets, books, BBO, settlement, index prices.
* Signed API: balances, positions, orders — limited to an allowlist of endpoints.
  There are no withdrawal, transfer or account-settings calls, by design.
* Orders: LIMIT only, price on the 1¢ grid inside [0.01, 0.99], explicit max price,
  flagged MANUAL_ORDER_INDICATOR_AUTOMATIC. Order entry stays disabled until the
  live broker enables it (Live switch on + strategy gates passed).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from ticklock import hard_rules
from ticklock.timeutil import mono_ms, now_ms
from ticklock.venue.auth import VenueSigner
from ticklock.venue.models import Book, UpDownMarket, parse_book, parse_market

USER_AGENT = "CrackerBot/0.1 (+https://github.com/spoolinyou/Poly-bot)"


class VenueError(Exception):
    def __init__(self, message: str, status: int | None = None, path: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.path = path


class OrderRefused(VenueError):
    """Raised before any network call when an order breaks a hard rule."""


@dataclass
class OrderRequest:
    market_slug: str
    intent: str                  # ORDER_INTENT_BUY_LONG | BUY_SHORT | SELL_LONG | SELL_SHORT
    price: Decimal               # limit price, YES terms (see docs: price refers to the YES side)
    quantity: Decimal
    tif: str = "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"
    post_only: bool = False
    good_till_ms: int | None = None
    client_tag: str = ""         # local trace id, not sent

    def body(self) -> dict[str, Any]:
        b: dict[str, Any] = {
            "marketSlug": self.market_slug,
            "type": "ORDER_TYPE_LIMIT",
            "price": {"value": f"{self.price:.2f}", "currency": "USD"},
            "quantity": float(self.quantity),
            "tif": self.tif,
            "intent": self.intent,
            "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
        }
        if self.post_only:
            b["participateDontInitiate"] = True
        if self.tif == "TIME_IN_FORCE_GOOD_TILL_DATE" and self.good_till_ms:
            b["goodTillTime"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.good_till_ms / 1000))
        return b


INTENTS = {"ORDER_INTENT_BUY_LONG", "ORDER_INTENT_SELL_LONG", "ORDER_INTENT_BUY_SHORT", "ORDER_INTENT_SELL_SHORT"}
TIFS = {"TIME_IN_FORCE_GOOD_TILL_CANCEL", "TIME_IN_FORCE_GOOD_TILL_DATE",
        "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL", "TIME_IN_FORCE_FILL_OR_KILL"}


def validate_order(req: OrderRequest, min_qty: Decimal = Decimal("0.01")) -> None:
    """Hard-rule checks that never depend on settings."""
    if not hard_rules.LIMIT_ORDERS_ONLY:  # pragma: no cover - constant
        raise OrderRefused("limit-only rule disabled")
    if req.intent not in INTENTS:
        raise OrderRefused(f"unknown intent {req.intent}")
    if req.intent in hard_rules.EXIT_INTENTS and not hard_rules.LIVE_EXITS_ENABLED:
        raise OrderRefused("sells before resolution are not verified on the venue (LIVE_EXITS_ENABLED is off)")
    if req.tif not in TIFS:
        raise OrderRefused(f"time in force {req.tif} not allowed")
    if not (hard_rules.MIN_PRICE <= req.price <= hard_rules.MAX_PRICE):
        raise OrderRefused(f"price {req.price} outside [0.01, 0.99]")
    if req.price != req.price.quantize(Decimal("0.01")):
        raise OrderRefused(f"price {req.price} not on the 1¢ grid")
    if req.quantity <= 0 or req.quantity < min_qty:
        raise OrderRefused(f"quantity {req.quantity} below minimum {min_qty}")
    if req.quantity != req.quantity.quantize(Decimal("0.01"), rounding=ROUND_DOWN):
        raise OrderRefused("quantity must have at most 2 decimals")


def _template(path: str) -> str:
    """Map a concrete path to its allowlist template (/v1/order/abc/cancel → /v1/order/{orderId}/cancel)."""
    return re.sub(r"^/v1/order/(?!preview$|close-position$)[^/]+", "/v1/order/{orderId}", path)


class RateLimiter:
    """Token bucket shared by every venue call (venue limit: 25 req/s per IP)."""

    def __init__(self, rate_per_s: float = 20.0, burst: int = 20) -> None:
        self.rate, self.capacity = rate_per_s, burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


@dataclass
class CallStats:
    last_latency_ms: dict[str, float] = field(default_factory=dict)
    errors: deque[int] = field(default_factory=lambda: deque(maxlen=200))   # mono ms of failures
    calls: int = 0

    def error_count(self, window_s: int) -> int:
        cutoff = mono_ms() - window_s * 1000
        return sum(1 for t in self.errors if t >= cutoff)


class VenueClient:
    def __init__(
        self,
        gateway_base: str = "https://gateway.polymarket.us",
        api_base: str = "https://api.polymarket.us",
        signer: VenueSigner | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 5.0,
        on_error: Callable[[str, int | None], Awaitable[None] | None] | None = None,
    ) -> None:
        for base, allowed in ((gateway_base, hard_rules.ALLOWED_PUBLIC_HOSTS),
                              (api_base, hard_rules.ALLOWED_SIGNED_HOSTS)):
            host = urlsplit(base).hostname or ""
            if transport is None and host not in allowed:
                raise ValueError(f"venue host {host!r} isn't allowlisted")
        self.gateway_base, self.api_base = gateway_base.rstrip("/"), api_base.rstrip("/")
        self.signer = signer
        self.limiter = RateLimiter()
        self.stats = CallStats()
        self.on_error = on_error
        self.last_list_truncated = False          # the last list_updown_markets stopped at its page cap
        self._trading_enabled = False
        self._http = httpx.AsyncClient(
            transport=transport, timeout=timeout_s,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    # ------------------------------------------------------------ plumbing
    async def close(self) -> None:
        await self._http.aclose()

    @property
    def has_keys(self) -> bool:
        return self.signer is not None

    def enable_trading(self, enabled: bool) -> None:
        """Only the live broker calls this, after checking the Live switch and gates."""
        self._trading_enabled = bool(enabled) and self.signer is not None

    @property
    def trading_enabled(self) -> bool:
        return self._trading_enabled

    async def _request(self, method: str, path: str, *, signed: bool = False,
                       params: Any = None,
                       json: dict[str, Any] | None = None) -> Any:
        if signed:
            if self.signer is None:
                raise VenueError("no API key configured", path=path)
            if (method.upper(), _template(path)) not in hard_rules.ALLOWED_SIGNED_ENDPOINTS:
                raise VenueError(f"{method} {path} is not an allowlisted signed endpoint", path=path)
        base = self.api_base if signed else self.gateway_base
        await self.limiter.acquire()
        headers = self.signer.headers(method, path) if signed and self.signer else {}
        t0 = time.perf_counter()
        self.stats.calls += 1
        try:
            resp = await self._http.request(method, base + path, params=params, json=json, headers=headers)
        except httpx.HTTPError as exc:
            await self._record_error(path, None)
            raise VenueError(f"network error: {type(exc).__name__}", path=path) from exc
        self.stats.last_latency_ms[_template(path)] = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            await self._record_error(path, resp.status_code)
            detail = resp.text[:300] if resp.status_code < 500 else ""
            raise VenueError(f"HTTP {resp.status_code} {detail}".strip(), resp.status_code, path)
        return resp.json() if resp.content else {}

    async def _record_error(self, path: str, status: int | None) -> None:
        self.stats.errors.append(mono_ms())
        if self.on_error:
            res = self.on_error(path, status)
            if asyncio.iscoroutine(res):
                await res

    # ------------------------------------------------------------ public market data
    async def list_markets_page(self, offset: int = 0, limit: int = 100, closed: bool = False,
                                end_date_min: str | None = None, categories: str = "crypto",
                                end_date_max: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"categories": categories, "closed": str(closed).lower(),
                                  "limit": limit, "offset": offset}
        if end_date_min:
            params["endDateMin"] = end_date_min
        if end_date_max:
            params["endDateMax"] = end_date_max
        data = await self._request("GET", "/v1/markets", params=params)
        return list(data.get("markets") or [])

    async def list_updown_markets(self, closed: bool = False, end_date_min: str | None = None,
                                  max_pages: int = 40, end_date_max: str | None = None) -> list[UpDownMarket]:
        """Up/Down markets from the crypto listing, ordered by market id (listing order), at most
        `max_pages` pages of 100. The listing also holds the venue's other crypto markets (range,
        above/below, one-touch: ~100 per coin and hour since 2026-12-06), so a page cap can cut Up/Down
        markets off: `last_list_truncated` says whether this call stopped at the cap (D74)."""
        out: list[UpDownMarket] = []
        self.last_list_truncated = False
        for page in range(max_pages):
            batch = await self.list_markets_page(offset=page * 100, closed=closed, end_date_min=end_date_min,
                                                 end_date_max=end_date_max)
            for m in batch:
                parsed = parse_market(m)
                if parsed:
                    out.append(parsed)
            if len(batch) < 100:
                break
        else:
            self.last_list_truncated = True
        return out

    async def list_upcoming_updown(self, now_ms_: int, ahead_s: int = 180) -> list[UpDownMarket]:
        """Up/Down windows that open within `ahead_s`. The venue lists them hours ahead as
        MARKET_STATUS_CLOSED (live, 2026-11-13); their expiry (endDate) is 30 min after the window
        ends, so the query asks for expiries in [now + 30 min, now + 30 min + 1 h + ahead]."""
        lo = now_ms_ // 1000 + 1800
        hi = lo + 3600 + ahead_s
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        # 20 pages: from half past each hour the range also holds the ~400 hourly range / above-below
        # markets that expire at :30 (D74); 5 pages could cut the next Up/Down windows off.
        found = await self.list_updown_markets(closed=True, end_date_min=time.strftime(fmt, time.gmtime(lo)),
                                               end_date_max=time.strftime(fmt, time.gmtime(hi)), max_pages=20)
        return [mk for mk in found if 0 < mk.window_start_ms - now_ms_ <= ahead_s * 1000]

    async def get_market(self, slug: str) -> UpDownMarket | None:
        data = await self._request("GET", f"/v1/market/slug/{slug}")
        return parse_market(data.get("market", data))

    async def get_book(self, slug: str) -> Book:
        data = await self._request("GET", f"/v1/markets/{slug}/book")
        return parse_book(data, now_ms())

    async def get_bbo(self, slug: str) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", f"/v1/markets/{slug}/bbo")
        return result

    async def get_settlement(self, slug: str) -> Decimal | None:
        data = await self._request("GET", f"/v1/markets/{slug}/settlement")
        val = data.get("settlement")
        return Decimal(str(val)) if val is not None else None

    async def index_history(self, assets: list[str], from_s: int, to_s: int = 0,
                            bucket: str = "ASSET_PRICE_BUCKET_1S") -> dict[str, Any]:
        params: list[tuple[str, str]] = [("assets", f"crypto:{a}") for a in assets[:10]]
        params += [("from", str(from_s)), ("to", str(to_s)), ("bucket", bucket)]
        result: dict[str, Any] = await self._request("GET", "/v1/asset-prices/history", params=params)
        return result

    async def price_history(self, slug: str, **params: Any) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", "/v1/price-history", params={"symbol": slug, **params})
        return result

    # ------------------------------------------------------------ signed: read only
    async def balances(self) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", "/v1/account/balances", signed=True)
        return result

    async def positions(self) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", "/v1/portfolio/positions", signed=True)
        return result

    async def open_orders(self) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", "/v1/orders/open", signed=True)
        return result

    async def get_order(self, order_id: str) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("GET", f"/v1/order/{order_id}", signed=True)
        return result

    async def preview_order(self, req: OrderRequest, min_qty: Decimal = Decimal("0.01")) -> dict[str, Any]:
        """Validates an order with the exchange without placing it. Unlike POST /v1/orders (flat body),
        the preview body wraps the order: {"request": CreateOrderRequest} (docs: Preview Order,
        checked 2026-11-03; a flat body answers HTTP 400 "Request is required")."""
        validate_order(req, min_qty)
        result: dict[str, Any] = await self._request("POST", "/v1/order/preview", signed=True,
                                                     json={"request": req.body()})
        return result

    # ------------------------------------------------------------ signed: order entry
    async def create_order(self, req: OrderRequest, min_qty: Decimal = Decimal("0.01")) -> dict[str, Any]:
        validate_order(req, min_qty)
        if not self._trading_enabled:
            raise OrderRefused("order entry is disabled (Live switch off or gates not passed)")
        result: dict[str, Any] = await self._request("POST", "/v1/orders", signed=True, json=req.body())
        return result

    async def cancel_order(self, order_id: str, market_slug: str) -> dict[str, Any]:
        # Cancels are always allowed (they only reduce risk), even with trading disabled.
        result: dict[str, Any] = await self._request("POST", f"/v1/order/{order_id}/cancel", signed=True,
                                                     json={"marketSlug": market_slug})
        return result

    async def cancel_all(self, slugs: list[str] | None = None) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("POST", "/v1/orders/open/cancel", signed=True,
                                                     json={"slugs": slugs or []})
        return result


def make_client(settings: Any, signer: VenueSigner | None = None) -> VenueClient:
    """The one way services build a venue client. VENUE_MODE=fixtures replays recorded public
    responses offline and always drops the signer, so nothing can be signed in that mode."""
    if settings.venue_mode == "fixtures":
        from ticklock.venue.fixtures import FixtureVenue
        fx = FixtureVenue(settings.venue_fixtures_dir or None)
        return VenueClient(settings.venue_gateway_base, settings.venue_api_base, None, transport=fx.transport())
    return VenueClient(settings.venue_gateway_base, settings.venue_api_base, signer)
