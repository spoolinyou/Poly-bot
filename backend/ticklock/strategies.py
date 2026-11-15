"""Candidate strategies (Section 4.3). Assume none work until proven.

Every candidate runs from day one in paper as stage "research" so the system
collects realistic simulated fills for research. A strategy becomes stage "paper"
(counted toward the live gate) only after passing its backtest gate, and "live"
only after its paper gate + the Live switch. Stages are stored on each trade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ticklock.signals.engine import Signal, State


@dataclass(frozen=True)
class StrategySpec:
    id: str
    name: str
    version: int
    description: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class EntryContext:
    signal: Signal
    horizon: str
    seconds_left: float
    window_s: int
    has_position: bool
    spot_p_up: float | None       # fair value using the spot-reconstructed raw index
    index_p_up: float | None      # fair value using the venue index alone
    book_age_ms: float | None     # time since the book last changed
    cross_window_gap: float | None  # mispricing vs windows sharing this end time (side-terms, + = cheap)


@dataclass(frozen=True)
class Intent:
    side: str
    size_scale: float            # 1.0 = LOCKED size, CALLED uses thresholds.called_size_fraction
    reason: str


def _state_scale(sig: Signal, called_fraction: float) -> float:
    return 1.0 if sig.state == State.LOCKED else called_fraction


# States in which no strategy may enter (system/risk problems, flips, settled).
NO_ENTRY = {State.HALTED, State.NO_TRADE_RISK, State.WATCHING, State.FLIPPED, State.LOCKED_AT_RISK, State.RESOLVED}
# States the early-value strategy may enter from (it uses its own confidence and edge bars).
EARLY_STATES = {State.UNDECIDED, State.LEAN, State.CALLED, State.NO_TRADE_NO_EDGE, State.LOCKED}


def may_enter(sig: Signal) -> bool:
    return sig.side is not None and sig.state not in NO_ENTRY


def decide(spec: StrategySpec, ctx: EntryContext, called_fraction: float) -> Intent | None:
    sig = ctx.signal
    if sig.side is None or ctx.has_position or not may_enter(sig):
        return None
    frac_left = ctx.seconds_left / max(ctx.window_s, 1)
    p = spec.params
    if spec.id.startswith("early_edge"):
        elapsed = 1 - frac_left
        conf, edge = sig.confidence or 0.0, sig.edge
        if (sig.state in EARLY_STATES and elapsed <= p.get("max_frac_elapsed", 0.5)
                and conf >= p.get("min_confidence", 0.65) and edge is not None and edge >= float(p.get("min_edge", 0.04))):
            return Intent(sig.side, _state_scale(sig, called_fraction),
                          f"early value: {conf:.0%} sure at {elapsed:.0%} of the window, edge {edge * 100:.1f}¢")
        return None
    if sig.state not in (State.CALLED, State.LOCKED):
        return None
    if spec.id == "favorite":
        if sig.price is not None and float(sig.price) >= float(p.get("min_price", 0.85)):
            return Intent(sig.side, _state_scale(sig, called_fraction), f"called favourite at {float(sig.price) * 100:.0f}¢")
        return None
    if spec.id == "late_window":
        if frac_left <= p.get("max_frac_left", 0.33):
            return Intent(sig.side, _state_scale(sig, called_fraction), f"late window ({frac_left:.0%} left)")
        return None
    if spec.id == "called_edge":
        return Intent(sig.side, _state_scale(sig, called_fraction), "edge at the call")
    if spec.id == "locked_only":
        if sig.state == State.LOCKED:
            return Intent(sig.side, 1.0, "final call")
        return None
    if spec.id == "feed_lag":
        if ctx.spot_p_up is None or ctx.index_p_up is None or ctx.book_age_ms is None:
            return None
        lead = ctx.spot_p_up - ctx.index_p_up
        if sig.side == "DOWN":
            lead = -lead
        if lead >= p.get("min_lead", 0.05) and ctx.book_age_ms >= p.get("min_book_age_ms", 400):
            return Intent(sig.side, _state_scale(sig, called_fraction), f"spot leads index by {lead:.1%}")
        return None
    if spec.id == "cross_window":
        if ctx.cross_window_gap is not None and ctx.cross_window_gap >= p.get("min_gap", 0.03):
            return Intent(sig.side, _state_scale(sig, called_fraction), f"cheap vs sibling windows by {ctx.cross_window_gap:.1%}")
        return None
    return None


CANDIDATES: list[StrategySpec] = [
    StrategySpec("called_edge", "Edge at the call", 1,
                 "Buy the called side whenever the signal is CALLED or LOCKED and the edge after fees "
                 "and slippage clears the minimum."),
    StrategySpec("late_window", "Late-window mispricing", 1,
                 "Same gate, but only in the last third of the window, when the outcome is nearly decided "
                 "and the price may lag fair value.", {"max_frac_left": 0.33}),
    StrategySpec("locked_only", "LOCKED calls only", 1,
                 "Enter only on LOCKED (≥97% and ≥3σ from the price to beat)."),
    StrategySpec("feed_lag", "Spot leads the index", 1,
                 "Enter when the spot-reconstructed index implies a fair value the book hasn't caught up "
                 "with (book unchanged for ≥400 ms).", {"min_lead": 0.05, "min_book_age_ms": 400}),
    StrategySpec("cross_window", "Cross-window consistency", 1,
                 "Windows ending at the same time share the same close value; buy the side that is "
                 "cheap relative to its sibling windows.", {"min_gap": 0.03}),
    StrategySpec("early_edge", "Early value", 1,
                 "Buy the model's side early in the window (before the market has priced the move in) when "
                 "its confidence and the edge after fees both clear their own bars — not waiting for CALLED.",
                 {"max_frac_elapsed": 0.5, "min_confidence": 0.65, "min_edge": 0.04}),
    StrategySpec("favorite", "Called favourite", 1,
                 "Buy the called side only when it already costs at least the minimum price (default 85¢). "
                 "Paper trades 2026-11-09 → 11-12 at 85¢+ won 162 of 169 had they been held; one loss costs "
                 "about ten wins, so it needs a large sample before it means anything.", {"min_price": 0.85}),
]

# Researched but not traded: maker quoting needs queue data (recorded now, evaluated in research),
# complete-set gaps can't exist on a one-book venue (DECISIONS D16), Kalshi cross-venue is off.
RESEARCH_ONLY = ["maker_quotes", "complete_set", "kalshi_cross_venue"]


def specs_for(runtime: Any) -> list[StrategySpec]:
    """The candidates with the tunable parameters from the runtime settings applied."""
    sp = runtime.strategy_params
    over = {
        "late_window": {"max_frac_left": sp.late_window_max_frac_left},
        "feed_lag": {"min_lead": sp.feed_lag_min_lead, "min_book_age_ms": sp.feed_lag_min_book_age_ms},
        "cross_window": {"min_gap": sp.cross_window_min_gap},
        "favorite": {"min_price": float(sp.favorite_min_price)},
        "early_edge": {"max_frac_elapsed": sp.early_edge_max_frac_elapsed,
                       "min_confidence": sp.early_edge_min_confidence, "min_edge": float(sp.early_edge_min_edge)},
    }
    return [StrategySpec(c.id, c.name, c.version, c.description, {**c.params, **over.get(c.id, {})})
            for c in CANDIDATES]


def by_id(sid: str) -> StrategySpec | None:
    return next((s for s in CANDIDATES if s.id == sid), None)
