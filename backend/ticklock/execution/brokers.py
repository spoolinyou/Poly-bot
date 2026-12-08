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

from ticklock import hard_rules
from ticklock.risk.sizing import levels_for_side, walk
from ticklock.venue.client import OrderRequest, VenueClient, VenueError
from ticklock.venue.fees import order_fee_bound
from ticklock.venue.models import Book

log = logging.getLogger(__name__)

PROBE_METHOD = "postonly-control-v2"   # stored with the answer; answers from older methods are discarded


def stored_convention_ok(conv: dict[str, Any]) -> bool:
    """A stored NO-side answer counts only if the current probe method produced it."""
    return conv.get("value") in ("yes_terms", "no_terms") and conv.get("method") == PROBE_METHOD


def _reason(text: str) -> str:
    """Normalise a refusal message so two refusals can be compared (numbers and ids removed)."""
    return " ".join("".join(ch if ch.isalpha() or ch.isspace() else " " for ch in text.lower()).split())[:120]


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
        self.no_side_convention = "unknown"     # unknown | yes_terms | no_terms | changed (blocked until a human clears it)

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

    def exit_request(self, slug: str, side: str, contracts: Decimal, limit: Decimal, tif: str,
                     good_till_ms: int | None = None) -> OrderRequest | None:
        """The venue order that would close `contracts` of a held position at ≥ `limit` (side terms), or None
        while that is not verified. UP: SELL_LONG at the YES price. DOWN: the docs disagree (SELL_SHORT vs
        BUY_LONG) and the price terms are open (market-mechanics, 2026-11-30) → None. Nothing here is sent
        while hard_rules.LIVE_EXITS_ENABLED is off: validate_order refuses every sell intent."""
        if not hard_rules.LIVE_EXITS_ENABLED or side != "UP":
            return None
        return OrderRequest(slug, "ORDER_INTENT_SELL_LONG", limit, contracts, tif, good_till_ms=good_till_ms)

    async def submit_exit(self, slug: str, side: str, contracts: Decimal, limit: Decimal, min_qty: Decimal,
                          tif: str = "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL", good_till_ms: int | None = None) -> FillReport:
        """Live exits are refused while selling early is unverified (hard rule LIVE_EXITS_ENABLED)."""
        req = self.exit_request(slug, side, contracts, limit, tif, good_till_ms)
        if req is None:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED",
                              detail="live exits are off: selling before resolution is not verified on the venue")
        try:
            resp = await self.client.create_order(req, min_qty)
        except VenueError as exc:
            return FillReport(Decimal(0), None, Decimal(0), status="REJECTED", detail=str(exc)[:300])
        return FillReport(Decimal(0), None, Decimal(0), status="OPEN", venue_order_id=str(resp.get("id") or ""))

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

    async def _preview_outcome(self, req: OrderRequest) -> tuple[str, str]:
        """('rejected', reason) | ('accepted', '') | ('error', detail) for one preview (never placed)."""
        try:
            preview = await self.client.preview_order(req)
        except VenueError as exc:
            if exc.status in (400, 409, 422):
                return "rejected", _reason(str(exc))
            return "error", str(exc)[:300]
        order = preview.get("order") or {}
        state = str(order.get("state") or "")
        if state in ("ORDER_STATE_REJECTED", "ORDER_STATE_CANCELED", "ORDER_STATE_EXPIRED"):
            why = order.get("rejectReason") or order.get("text") or order.get("reason") or state
            return "rejected", _reason(str(why))
        return "accepted", ""

    async def probe_no_side_convention(self, slug: str, best_bid: Decimal, best_ask: Decimal) -> dict[str, Any]:
        """Learn how the venue reads a NO order's price from behaviour, with three POST-ONLY previews
        (never placed). Post-only ('participateDontInitiate') is refused when it would match at once.
          resting: BUY_LONG post-only 10¢ below the bid — can't cross; must be ACCEPTED, which shows
                   the account and order shape pass (otherwise every refusal looks alike) → else 'unknown'
          control: BUY_LONG post-only at the best ask — crosses under any reading; must be REFUSED,
                   which shows previews evaluate crossing → else 'unknown'
          test:    BUY_SHORT post-only at X = best bid − 10¢, with the bid in [0.15, 0.45]:
                   YES terms → sell YES at X, below the bid → crosses → refused like the control
                   NO terms  → sell YES at 1 − X, ≥ 15¢ above the bid → rests → accepted
        The echoed side/price is NOT evidence: BUY_SHORT is a SELL on the YES book either way, and
        an echo of the submitted price fits both readings (docs/failures.md, 2026-11-09)."""
        base = {"method": PROBE_METHOD, "slug": slug, "best_bid": str(best_bid), "best_ask": str(best_ask)}
        if not (Decimal("0.15") <= best_bid <= Decimal("0.45")) or not (best_bid < best_ask <= Decimal("0.99")):
            return {**base, "result": "skipped", "detail": "book outside the probe's range"}
        x = (best_bid - Decimal("0.10")).quantize(Decimal("0.01"))
        resting = OrderRequest(slug, "ORDER_INTENT_BUY_LONG", x, Decimal("1"),
                               tif="TIME_IN_FORCE_GOOD_TILL_CANCEL", post_only=True)
        control = OrderRequest(slug, "ORDER_INTENT_BUY_LONG", best_ask.quantize(Decimal("0.01")), Decimal("1"),
                               tif="TIME_IN_FORCE_GOOD_TILL_CANCEL", post_only=True)
        test = OrderRequest(slug, "ORDER_INTENT_BUY_SHORT", x, Decimal("1"),
                            tif="TIME_IN_FORCE_GOOD_TILL_CANCEL", post_only=True)
        r_out, r_why = await self._preview_outcome(resting)
        c_out, c_why = await self._preview_outcome(control)
        t_out, t_why = await self._preview_outcome(test)
        res = {**base, "probe_price": str(x), "resting": [r_out, r_why], "control": [c_out, c_why],
               "test": [t_out, t_why]}
        if "error" in (r_out, c_out, t_out):
            result = "error"
        elif r_out != "accepted":
            result = "unknown"            # even a resting order is refused (funds, shape…): can't tell
        elif c_out == "accepted":
            result = "unknown"            # previews don't check crossing: can't tell
        elif t_out == "rejected" and t_why == c_why:
            result = "yes_terms"          # refused for the same reason as a crossing order
        elif t_out == "accepted":
            result = "no_terms"           # rested: the venue read X as a NO price
        else:
            result = "unknown"            # refused for some other reason
        return {**res, "result": result}

    async def cancel_all(self) -> int:
        try:
            resp = await self.client.cancel_all()
        except VenueError as exc:
            log.error("cancel_all failed: %s", exc)
            return -1
        return len(resp.get("canceledOrderIds") or [])
