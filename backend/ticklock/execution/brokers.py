"""Brokers: paper and live share one interface and one code path (Section 4.1 step 8).

An entry is (market, side, contracts, limit in the side's own terms):
UP buys YES at ≤ limit; DOWN buys NO at ≤ limit (= selling YES at ≥ 1 − limit).

PaperBroker fills IOC limit orders against the live book seen after the entry jitter,
level by level (partial fills), with the venue's fee formula and banker's rounding.
LiveBroker sends the order to the venue — only after the venue client's order entry
was enabled by the Live switch logic. How the venue reads the price of a NO order is
UNVERIFIED (market-mechanics §5); DOWN entries stay blocked until a preview probe
(which never places an order) settles it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from ticklock.risk.sizing import levels_for_side, walk
from ticklock.venue.client import OrderRequest, VenueClient, VenueError
from ticklock.venue.fees import order_fee_bound
from ticklock.venue.models import Book

log = logging.getLogger(__name__)


@dataclass
class Entry:
    slug: str
    side: str                 # UP | DOWN
    contracts: Decimal
    limit: Decimal            # side's own terms
    tif: str = "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"
    post_only: bool = False
    good_till_ms: int | None = None


@dataclass
class FillReport:
    filled_qty: Decimal
    avg_price: Decimal | None        # side's own terms
    fee: Decimal
    fills: list[tuple[Decimal, Decimal]] = field(default_factory=list)   # (price, qty) side terms
    status: str = "FILLED"           # FILLED | PARTIAL | NOT_FILLED | REJECTED
    venue_order_id: str | None = None
    detail: str = ""


class Broker(Protocol):
    mode: str

    async def submit(self, entry: Entry, book: Book, theta: Decimal, min_qty: Decimal) -> FillReport:
        ...

    async def cancel_all(self) -> int:
        ...


class PaperBroker:
    mode = "paper"

    async def submit(self, entry: Entry, book: Book, theta: Decimal, min_qty: Decimal) -> FillReport:
        fills = walk(levels_for_side(book, entry.side), entry.contracts, entry.limit)
        qty = sum((f.qty for f in fills), Decimal(0))
        if qty < min_qty:
            return FillReport(Decimal(0), None, Decimal(0), status="NOT_FILLED",
                              detail="no liquidity at or better than the limit price")
        # The fee uses p(1−p), so NO prices give the same fee as their YES complement.
        fee = order_fee_bound([(f.price, f.qty) for f in fills], theta)
        paid = sum((f.price * f.qty for f in fills), Decimal(0))
        status = "FILLED" if qty >= entry.contracts else "PARTIAL"
        return FillReport(qty, (paid / qty).quantize(Decimal("0.0001")), fee,
                          [(f.price, f.qty) for f in fills], status)

    async def cancel_all(self) -> int:
        return 0


class LiveBroker:
    mode = "live"

    def __init__(self, client: VenueClient, poll_s: float = 0.25, max_wait_s: float = 3.0) -> None:
        self.client = client
        self.poll_s, self.max_wait_s = poll_s, max_wait_s
        self.no_side_convention = "unknown"     # unknown | yes_terms | no_terms

    def venue_request(self, entry: Entry) -> OrderRequest | None:
        if entry.side == "UP":
            return OrderRequest(entry.slug, "ORDER_INTENT_BUY_LONG", entry.limit, entry.contracts, entry.tif,
                                post_only=entry.post_only, good_till_ms=entry.good_till_ms)
        if self.no_side_convention == "yes_terms":
            return OrderRequest(entry.slug, "ORDER_INTENT_BUY_SHORT", Decimal(1) - entry.limit, entry.contracts,
                                entry.tif, post_only=entry.post_only, good_till_ms=entry.good_till_ms)
        if self.no_side_convention == "no_terms":
            return OrderRequest(entry.slug, "ORDER_INTENT_BUY_SHORT", entry.limit, entry.contracts, entry.tif,
                                post_only=entry.post_only, good_till_ms=entry.good_till_ms)
        return None

    async def place_resting(self, entry: Entry, min_qty: Decimal) -> FillReport:
        """Place a GOOD_TILL_DATE, post-only limit buy and return at once (status OPEN).
        It expires on its own at `good_till_ms` even if the Engine dies; the Engine polls it."""
        if entry.tif != "TIME_IN_FORCE_GOOD_TILL_DATE" or not entry.post_only or not entry.good_till_ms:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED",
                              detail="resting entries must be good-till-date and post-only")
        req = self.venue_request(entry)
        if req is None:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED",
                              detail="NO-side price convention not yet confirmed by the preview probe")
        try:
            resp = await self.client.create_order(req, min_qty)
        except VenueError as exc:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED", detail=str(exc)[:300])
        return FillReport(Decimal(0), None, Decimal(0), status="OPEN", venue_order_id=str(resp.get("id") or ""))

    async def poll(self, entry_side: str, venue_order_id: str) -> FillReport:
        """Current fill state of a venue order (side terms)."""
        try:
            order = (await self.client.get_order(venue_order_id)).get("order", {})
        except VenueError as exc:
            return FillReport(Decimal(0), None, Decimal(0), status="UNKNOWN", venue_order_id=venue_order_id,
                              detail=str(exc)[:300])
        qty = Decimal(str(order.get("cumQuantity") or 0))
        avg = (order.get("avgPx") or {}).get("value")
        fee = Decimal(str((order.get("commissionNotionalTotalCollected") or {}).get("value") or 0))
        avg_yes = Decimal(str(avg)) if avg is not None else None
        avg_side = avg_yes if entry_side == "UP" or avg_yes is None else Decimal(1) - avg_yes
        state = str(order.get("state", ""))
        done = state in ("ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED", "ORDER_STATE_EXPIRED")
        return FillReport(qty, avg_side, fee, [(avg_side, qty)] if avg_side is not None and qty > 0 else [],
                          state if done else "OPEN", venue_order_id, state)

    async def cancel(self, venue_order_id: str, slug: str) -> bool:
        try:
            await self.client.cancel_order(venue_order_id, slug)
            return True
        except VenueError as exc:
            log.error("cancel %s failed: %s", venue_order_id, exc)
            return False

    async def submit(self, entry: Entry, book: Book, theta: Decimal, min_qty: Decimal) -> FillReport:
        req = self.venue_request(entry)
        if req is None:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED",
                              detail="NO-side price convention not yet confirmed by the preview probe")
        try:
            resp = await self.client.create_order(req, min_qty)
        except VenueError as exc:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED", detail=str(exc)[:300])
        oid = str(resp.get("id") or "")
        order: dict[str, Any] = {}
        waited = 0.0
        while waited < self.max_wait_s:
            try:
                order = (await self.client.get_order(oid)).get("order", {})
            except VenueError as exc:
                log.warning("get_order %s failed: %s", oid, exc)
            if order.get("state", "") in ("ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED",
                                          "ORDER_STATE_EXPIRED"):
                break
            await asyncio.sleep(self.poll_s)
            waited += self.poll_s
        qty = Decimal(str(order.get("cumQuantity") or 0))
        avg = (order.get("avgPx") or {}).get("value")
        fee = Decimal(str((order.get("commissionNotionalTotalCollected") or {}).get("value") or 0))
        if qty <= 0:
            return FillReport(Decimal(0), None, Decimal(0), status="NOT_FILLED", venue_order_id=oid,
                              detail=str(order.get("state", "unknown")))
        avg_yes = Decimal(str(avg)) if avg is not None else None
        avg_side = avg_yes if entry.side == "UP" or avg_yes is None else Decimal(1) - avg_yes
        status = "FILLED" if qty >= entry.contracts else "PARTIAL"
        return FillReport(qty, avg_side, fee, [(avg_side or Decimal(0), qty)], status, oid)

    async def probe_no_side_convention(self, slug: str, best_bid: Decimal) -> dict[str, Any]:
        """Preview (never places) a 1-contract NO order whose two readings differ, and record what
        the venue echoes. Price X = best YES bid − 20¢:
          YES terms → 'sell YES at ≥ X' would trade now (X is below the bid);
          NO terms  → 'buy NO at ≤ X' = sell YES at ≥ 1 − X, far above the bid, would rest."""
        x = max(Decimal("0.01"), (best_bid - Decimal("0.20")).quantize(Decimal("0.01")))
        req = OrderRequest(slug, "ORDER_INTENT_BUY_SHORT", x, Decimal("1"))
        try:
            preview = await self.client.preview_order(req)
        except VenueError as exc:
            return {"result": "error", "detail": str(exc)[:300]}
        order = preview.get("order") or {}
        echo_side, echo_px = order.get("side"), (order.get("price") or {}).get("value")
        cum = Decimal(str(order.get("cumQuantity") or 0))
        avg = (order.get("avgPx") or {}).get("value")
        result = "unknown"
        if cum > 0 or avg is not None:
            result = "yes_terms"           # would trade immediately → price read as YES
        elif echo_px is not None and Decimal(str(echo_px)) == Decimal(1) - x:
            result = "no_terms"            # venue converted our NO price to YES terms
        self.no_side_convention = result if result != "unknown" else self.no_side_convention
        return {"result": result, "probe_price": str(x), "echo_side": echo_side, "echo_price": echo_px,
                "echo_cum_qty": str(cum), "echo_avg": avg}

    async def cancel_all(self) -> int:
        try:
            resp = await self.client.cancel_all()
        except VenueError as exc:
            log.error("cancel_all failed: %s", exc)
            return -1
        return len(resp.get("canceledOrderIds") or [])
