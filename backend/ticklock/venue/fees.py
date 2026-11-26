"""Polymarket US trading fees.

Fee schedule (docs.polymarket.us/fees, effective 2026-11-11 1:00 PM ET, checked 2026-11-12):
    fee = Θ × C × p × (1 − p)        p = trade price in YES terms, C = contracts
    taker Θ is tiered by trailing-30-day taker volume: 0.095 below $10k, 0.085 below $50k,
    0.075 below $250k, 0.0695 from $250k (new accounts: 0.0695 for their first 7 days).
    The public market list reports `feeCoefficient: 0.095` on Up/Down markets since the change;
    it is read per market at runtime. Until 2026-11-11 it was a flat 0.0695.
    maker rebate: Tier 1 (< $10M trailing maker volume) → none
    maker (standard, non-combo) fills: no fee; Tier 1 maker rebate 0
        (docs.polymarket.us/fees, "effective exchange-wide from 09:45 PM ET, Wednesday, November 25, 2026",
        read 2026-11-26). That page also lists API taker trades at a flat 0.0695; we keep reading
        `feeCoefficient` per market and default to the highest tier, so fees are never understated.
    rounding: each fill rounded to the cent with banker's rounding; an order's total
    never exceeds the banker's rounding of its cumulative exact fee.

Gates use `order_fee_bound`, an upper bound on what an order can be charged.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")
MAKER_FEE = Decimal("0")                  # standard maker fills: no fee, no rebate at our tier
# Only used when a market omits feeCoefficient (logged). The highest tier, so a missing value can
# only make a trade look worse than it is, never better.
DEFAULT_TAKER_THETA = Decimal("0.095")


def exact_fee(contracts: Decimal, price: Decimal, theta: Decimal) -> Decimal:
    """Unrounded fee for one fill. Symmetric: buying NO at q = selling YES at 1 − q."""
    if contracts <= 0:
        return Decimal(0)
    return theta * contracts * price * (1 - price)


def round_fee(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_EVEN)


def order_fee_bound(fills: Iterable[tuple[Decimal, Decimal]], theta: Decimal) -> Decimal:
    """Upper bound on an order's total fee for (price, contracts) fills, per the venue's
    cap rule (total ≤ banker's rounding of the cumulative exact fee)."""
    return round_fee(sum((exact_fee(qty, px, theta) for px, qty in fills), Decimal(0)))


def per_contract_fee(price: Decimal, theta: Decimal) -> Decimal:
    """Exact (unrounded) fee per contract — used for edge estimates."""
    return theta * price * (1 - price)
