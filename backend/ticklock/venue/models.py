"""Typed views of Polymarket US Retail API payloads.

Prices are Decimals in YES terms (the venue's book is the YES side; buying NO at q
is selling YES at 1 − q). Field names follow the live API (recorded fixtures in
tests/fixtures/venue, 2026-11-02).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ticklock.timeutil import parse_iso_ms

UP_DOWN = "ASSET_PRICE_MARKET_TYPE_UP_DOWN"


def dec(value: Any) -> Decimal | None:
    """Decimal from a venue amount ({"value": "0.55"}), a numeric string, or a number."""
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        value = value.get("value")
        if value is None or value == "":
            return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@dataclass(frozen=True)
class UpDownMarket:
    slug: str
    market_id: str
    question: str
    rules_text: str
    asset: str                      # "btc", "eth", "sol", "xrp"
    asset_class: str                # "ASSET_CLASS_CRYPTO"
    index_symbol: str               # "BRTI", "ETHUSD_RTI", ...
    horizon: str                    # "5m", "15m", "1h", "1d", ...
    window_start_ms: int
    window_end_ms: int
    price_to_beat: Decimal | None
    settlement_price: Decimal | None
    price_decimals: int
    status: str
    ep3_status: str
    active: bool
    closed: bool
    fee_coefficient: Decimal | None
    tick_size: Decimal
    min_qty: Decimal
    best_bid: Decimal | None
    best_ask: Decimal | None
    listed_ms: int | None
    expires_ms: int | None
    # The side the venue paid out ("UP"/"DOWN"), from `outcomePrices` once the market is RESOLVED
    # (Yes = Up). Agrees with settlement ≥ price to beat on every market checked (D74).
    resolved_outcome: str | None = None
    raw: dict[str, Any] = field(repr=False, compare=False, hash=False, default_factory=dict)

    @property
    def window_s(self) -> int:
        return (self.window_end_ms - self.window_start_ms) // 1000

    @property
    def series(self) -> str:
        return f"{self.asset}-updown-{self.horizon}"

    @property
    def is_resolved(self) -> bool:
        return self.status == "MARKET_STATUS_RESOLVED" or self.settlement_price is not None

    def stamped_outcome(self) -> str | None:
        """'UP' / 'DOWN' from the two stamped values (ties settle Up), or None while either is missing."""
        if self.price_to_beat is None or self.settlement_price is None:
            return None
        return "UP" if self.settlement_price >= self.price_to_beat else "DOWN"

    def outcome(self) -> str | None:
        """'UP' / 'DOWN' once the market is settled: the side the venue paid when it has resolved the
        market, else settlement ≥ price to beat when both are stamped. The two agreed on all 3,157
        windows checked (2026-12-06..08); the venue's payout decides P&L, so it wins a disagreement,
        which the Engine reports. On 2026-12-06/07 the venue resolved 151 windows with a settlement
        but no price to beat; graded from the stamps alone they could never be graded (D74)."""
        return self.resolved_outcome or self.stamped_outcome()


def parse_market(m: dict[str, Any]) -> UpDownMarket | None:
    """Parse a market payload; returns None for anything that isn't an automated Up/Down market."""
    terms = m.get("assetPriceTerms") or {}
    if terms.get("marketType") != UP_DOWN:
        return None
    asset = (terms.get("asset") or {})
    ws, we = parse_iso_ms(terms.get("windowStart")), parse_iso_ms(terms.get("windowEnd"))
    if ws is None or we is None or we <= ws:
        return None
    return UpDownMarket(
        slug=str(m.get("slug", "")),
        market_id=str(m.get("id", "")),
        question=str(m.get("question") or m.get("title") or ""),
        rules_text=str(m.get("description") or ""),
        asset=str(asset.get("symbol") or "").lower(),
        asset_class=str(asset.get("assetClass") or ""),
        index_symbol=str(terms.get("indexSymbol") or ""),
        horizon=str(terms.get("horizon") or ""),
        window_start_ms=ws,
        window_end_ms=we,
        price_to_beat=dec(terms.get("priceToBeat")),
        settlement_price=dec(terms.get("settlementPrice")),
        price_decimals=int(terms.get("priceDecimals") or 2),
        status=str(m.get("status") or ""),
        ep3_status=str(m.get("ep3Status") or ""),
        active=bool(m.get("active")),
        closed=bool(m.get("closed")),
        fee_coefficient=dec(m.get("feeCoefficient")),
        tick_size=dec(m.get("orderPriceMinTickSize")) or Decimal("0.01"),
        min_qty=dec(m.get("minimumTradeQty")) or Decimal("0.01"),
        best_bid=dec(m.get("bestBidQuote")),
        best_ask=dec(m.get("bestAskQuote")),
        listed_ms=parse_iso_ms(m.get("startDate")),
        expires_ms=parse_iso_ms(m.get("endDate")),
        resolved_outcome=resolved_outcome(m),
        raw=m,
    )


def resolved_outcome(m: dict[str, Any]) -> str | None:
    """The side a RESOLVED Up/Down market paid: `outcomes` ["Yes","No"] (Yes = Up) with `outcomePrices`
    exactly 1 and 0. Anything else (not resolved, unknown labels, a split or partial price) is None —
    never a guess."""
    if m.get("status") != "MARKET_STATUS_RESOLVED":
        return None
    try:
        labels = m.get("outcomes")
        prices = m.get("outcomePrices")
        labels = json.loads(labels) if isinstance(labels, str) else labels
        prices = json.loads(prices) if isinstance(prices, str) else prices
    except (TypeError, ValueError):
        return None
    if not isinstance(labels, list) or not isinstance(prices, list) or len(labels) != 2 or len(prices) != 2:
        return None
    paid = {str(lbl).strip().lower(): dec(p) for lbl, p in zip(labels, prices, strict=True)}
    yes, no = paid.get("yes"), paid.get("no")
    if yes == 1 and no == 0:
        return "UP"
    if yes == 0 and no == 1:
        return "DOWN"
    return None


@dataclass(frozen=True)
class Level:
    price: Decimal
    qty: Decimal


@dataclass
class Book:
    slug: str
    bids: list[Level]          # best (highest) first
    asks: list[Level]          # best (lowest) first
    state: str
    exchange_ms: int | None
    local_ms: int
    last_trade: Decimal | None = None

    @property
    def best_bid(self) -> Decimal | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> Decimal | None:
        return self.asks[0].price if self.asks else None

    @property
    def mid(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    @property
    def crossed(self) -> bool:
        return self.best_bid is not None and self.best_ask is not None and self.best_bid >= self.best_ask

    def depth(self, side: str, levels: int = 10) -> Decimal:
        book = self.bids if side == "bid" else self.asks
        return sum((lv.qty for lv in book[:levels]), Decimal(0))


def _levels(raw: list[dict[str, Any]] | None, reverse: bool) -> list[Level]:
    out: list[Level] = []
    for entry in raw or []:
        px, qty = dec(entry.get("px")), dec(entry.get("qty"))
        if px is None or qty is None or qty <= 0:
            continue
        out.append(Level(px, qty))
    out.sort(key=lambda lv: lv.price, reverse=reverse)
    return out


def parse_book(payload: dict[str, Any], local_ms: int) -> Book:
    md = payload.get("marketData", payload)
    stats = md.get("stats") or {}
    return Book(
        slug=str(md.get("marketSlug", "")),
        bids=_levels(md.get("bids"), reverse=True),
        asks=_levels(md.get("offers"), reverse=False),
        state=str(md.get("state") or ""),
        exchange_ms=parse_iso_ms(md.get("transactTime")),
        local_ms=local_ms,
        last_trade=dec(stats.get("lastTradePx")),
    )


@dataclass(frozen=True)
class Trade:
    slug: str
    price: Decimal
    qty: Decimal
    exchange_ms: int | None
    local_ms: int
    taker_side: str            # "ORDER_SIDE_BUY" / "ORDER_SIDE_SELL" (YES terms)


def parse_trade(payload: dict[str, Any], local_ms: int) -> Trade | None:
    t = payload.get("trade", payload)
    px, qty = dec(t.get("price")), dec(t.get("quantity"))
    if px is None or qty is None:
        return None
    return Trade(
        slug=str(t.get("marketSlug", "")),
        price=px,
        qty=qty,
        exchange_ms=parse_iso_ms(t.get("tradeTime")),
        local_ms=local_ms,
        taker_side=str((t.get("taker") or {}).get("side") or ""),
    )


@dataclass(frozen=True)
class IndexPoint:
    """One second of the venue's settlement statistic for an asset.

    Verified 2026-11-02 (24/24 stamps): for crypto the 1-second value at second s is
    the 60-second average of the RTI index over [s−59, s]; each stamped priceToBeat /
    settlementPrice equals the value at T−1 for its boundary T.
    """

    asset: str
    second: int                # bucket start, unix seconds
    value: Decimal
    tick_count: int


def parse_index_series(payload: dict[str, Any]) -> dict[str, list[IndexPoint]]:
    out: dict[str, list[IndexPoint]] = {}
    for series in payload.get("series") or []:
        asset = str((series.get("asset") or {}).get("symbol") or "").lower()
        pts: list[IndexPoint] = []
        for c in series.get("candles") or []:
            v = dec(c.get("close"))
            if v is None or int(c.get("tickCount") or 0) == 0:
                continue  # gap-filled candle: no new publication
            pts.append(IndexPoint(asset, int(c["timestamp"]), v, int(c.get("tickCount") or 0)))
        out[asset] = pts
    return out
