"""Bag sizing (Section 6).

Risk per trade = amount paid (a binary contract can go to zero). Size is the
smallest of: the preset cap, Kelly fraction × full Kelly, and 20% of visible depth
at acceptable prices. Full Kelly for a contract bought at all-in cost c with win
probability p: f* = (p − c) / (1 − c), with p shrunk toward the market price.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from ticklock import hard_rules
from ticklock.venue.fees import exact_fee
from ticklock.venue.models import Book, Level


@dataclass(frozen=True)
class Fill:
    price: Decimal        # YES price of the level
    qty: Decimal


@dataclass
class SizeDecision:
    contracts: Decimal
    usd: Decimal               # amount paid incl. fees
    limit: Decimal             # limit in the side's own terms (UP: YES price, DOWN: NO price)
    max_price: Decimal         # the same limit in YES terms (DOWN: the lowest YES bid accepted)
    binding: str               # which cap set the size
    explanation: str
    kelly_full: float
    avg_cost: Decimal          # per contract incl. fee (in the side's own terms)


def shrink(p_model: float, p_market: float | None, weight: float) -> float:
    if p_market is None:
        return p_model
    return weight * p_model + (1 - weight) * p_market


def full_kelly(p: float, cost: float) -> float:
    if cost >= 1 or cost <= 0:
        return 0.0
    return max(0.0, (p - cost) / (1 - cost))


def levels_for_side(book: Book, side: str) -> list[Level]:
    """Levels in the side's own price terms, best first (UP buys YES asks; DOWN buys NO = YES bids)."""
    if side == "UP":
        return list(book.asks)
    return [Level(Decimal(1) - lv.price, lv.qty) for lv in book.bids]


def depth_within(levels: list[Level], limit: Decimal) -> Decimal:
    return sum((lv.qty for lv in levels if lv.price <= limit), Decimal(0))


def walk(levels: list[Level], qty: Decimal, limit: Decimal) -> list[Fill]:
    out: list[Fill] = []
    left = qty
    for lv in levels:
        if lv.price > limit or left <= 0:
            break
        take = min(lv.qty, left)
        out.append(Fill(lv.price, take))
        left -= take
    return out


def size_trade(*, side: str, book: Book, balance: Decimal, p_cal: float, theta: Decimal,
               risk_fraction: Decimal, kelly_fraction: Decimal, size_multiplier: Decimal,
               min_edge: Decimal, preset_name: str, min_qty: Decimal = Decimal("0.01")) -> SizeDecision | None:
    """Return the order size, or None when nothing passes the edge requirement."""
    levels = levels_for_side(book, side)
    if not levels or balance <= 0:
        return None
    p_side = p_cal if side == "UP" else 1 - p_cal
    best = levels[0].price
    # Acceptable prices: those still leaving min_edge after the fee.
    acceptable = [lv for lv in levels
                  if Decimal(str(p_side)) - lv.price - exact_fee(Decimal(1), lv.price, theta) >= min_edge]
    if not acceptable:
        return None
    limit = min(acceptable[-1].price, best + Decimal(hard_rules.MAX_SLIPPAGE_TICKS) * Decimal("0.01"))
    visible = depth_within(levels, limit)
    depth_cap_qty = (visible * hard_rules.MAX_DEPTH_FRACTION).quantize(Decimal("0.01"), rounding=ROUND_DOWN)

    all_in = float(best + exact_fee(Decimal(1), best, theta))
    kelly = full_kelly(p_side, all_in)
    kelly_usd = Decimal(str(kelly)) * kelly_fraction * balance
    preset_usd = risk_fraction * balance
    usd_cap = min(preset_usd, kelly_usd) * size_multiplier
    binding = "preset cap" if preset_usd <= kelly_usd else "Kelly"

    unit_cost = best + exact_fee(Decimal(1), best, theta)
    qty_by_usd = (usd_cap / unit_cost).quantize(Decimal("0.01"), rounding=ROUND_DOWN) if unit_cost > 0 else Decimal(0)
    qty = qty_by_usd
    if depth_cap_qty < qty:
        qty, binding = depth_cap_qty, "book depth"
    if qty < min_qty:
        return None
    fills = walk(levels, qty, limit)
    filled = sum((f.qty for f in fills), Decimal(0))
    if filled < min_qty:
        return None
    paid = sum((f.price * f.qty for f in fills), Decimal(0))
    fee = sum((exact_fee(f.qty, f.price, theta) for f in fills), Decimal(0))
    avg = (paid + fee) / filled
    # The venue's limit price is in YES terms: buying NO at ≤ L means selling YES at ≥ 1 − L.
    max_price_yes = limit if side == "UP" else Decimal(1) - limit
    usd = (paid + fee).quantize(Decimal("0.01"))
    return SizeDecision(
        contracts=filled, usd=usd, limit=limit, max_price=max_price_yes, binding=binding, kelly_full=kelly,
        avg_cost=avg.quantize(Decimal("0.0001")),
        explanation=f"{preset_name.title()}: ${usd} — capped by {binding}",
    )
