"""Polymarket US trading fees.

Fee schedule (docs.polymarket.us/fees, effective 2026-10-19, checked 2026-11-02):
    fee = Θ × C × p × (1 − p)        p = trade price in YES terms, C = contracts
    taker Θ = 0.0695 (Table Tennis 0.10); read per market from `feeCoefficient`
    maker (standard, non-combo) fills: no fee; rebate by 30-day maker volume, Tier 1 (< $10M) → 0
        (docs.polymarket.us/fees, effective 2026-11-25, checked 2026-11-26)
    rounding: each fill rounded to the cent with banker's rounding; an order's total
    never exceeds the banker's rounding of its cumulative exact fee.

Gates use `order_fee_bound`, an upper bound on what an order can be charged.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")
MAKER_FEE = Decimal("0")                  # standard maker fills, our tier: no fee, no rebate
DEFAULT_TAKER_THETA = Decimal("0.0695")   # only used when a market omits feeCoefficient (logged)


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
