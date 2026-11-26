"""Patient entries: a resting limit buy placed after a call, filled only if the market comes to it.

Pure rules shared by the Engine (paper and live) so they can be unit-tested without a venue.
Safety, in this order:
* the limit never exceeds the sizing gate's max price (edge after fees ≥ min_edge at the limit);
* live orders are GOOD_TILL_DATE (expire on their own) and post-only (never take liquidity);
* cancelled on a weaker or flipped call, any risk condition, a fast index move (hard rule),
  the wait limit, or near the window's close; the dead-man switch and kill switch cancel all.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Any

from ticklock import hard_rules
from ticklock.config_schema import EntryCfg

TICK = Decimal("0.01")


@dataclass
class RestingOrder:
    id: str
    strategy_id: str
    stage: str
    mode: str                  # paper | live
    slug: str
    side: str                  # UP | DOWN
    limit: Decimal             # side terms
    contracts: Decimal
    placed_ms: int
    expires_ms: int
    trace_id: str
    why: str
    state_at_call: str
    conf_at_call: float
    edge_at_call: float
    quote_at_call: Decimal     # side ask when the call was made
    venue_order_id: str | None = None
    last_poll_ms: int = 0
    filled_qty: Decimal = Decimal(0)
    extra: dict[str, Any] = field(default_factory=dict)


def limit_for(quote: Decimal | None, gate_limit: Decimal, cfg: EntryCfg) -> Decimal | None:
    """Resting price in side terms: below the ask by `discount`, capped, never above the sizing gate's
    limit (also side terms — the price where edge after fees still clears min_edge)."""
    if quote is None:
        return None
    lim = min(quote - cfg.discount, cfg.price_cap, gate_limit).quantize(TICK, rounding=ROUND_DOWN)
    if lim < hard_rules.MIN_PRICE:
        return None
    return lim


def fast_move(series: dict[int, float], now_s: int, sigma_per_s: float | None, window_s: int = 5) -> bool:
    """Hard rule: the index moved more than FAST_MOVE_CANCEL_SIGMA × σ√window in the last `window_s`."""
    if not sigma_per_s or sigma_per_s <= 0 or now_s not in series:
        return False
    past = [s for s in series if now_s - window_s <= s < now_s]
    if not past:
        return False
    move = abs(series[now_s] - series[min(past)])
    return move > hard_rules.FAST_MOVE_CANCEL_SIGMA * sigma_per_s * math.sqrt(max(1, now_s - min(past)))


def cancel_reason(o: RestingOrder, *, now_ms: int, window_end_ms: int, state: str | None, side: str | None,
                  risk: bool, halted: bool, fast: bool, cfg: EntryCfg) -> str | None:
    """Why a resting entry must go, or None to keep it."""
    if halted:
        return "halted"
    if state in ("CALLED", "LOCKED") and side is not None and side != o.side:
        return "call flipped"
    if state not in ("CALLED", "LOCKED") or side != o.side:
        return "call weakened"
    if risk:
        return "risk condition"
    if fast:
        return "fast move"
    if now_ms >= o.expires_ms:
        return "waited too long"
    if (window_end_ms - now_ms) / 1000 < max(cfg.min_seconds_left, hard_rules.RESTING_MIN_SECONDS_LEFT):
        return "window closing"
    return None


def paper_fills(o: RestingOrder, side_ask: Decimal | None, through_ticks: int) -> bool:
    """A paper resting buy fills only when the ask trades *through* the limit (queue haircut)."""
    t = max(through_ticks, hard_rules.RESTING_MIN_THROUGH_TICKS)
    return side_ask is not None and side_ask <= o.limit - t * TICK
