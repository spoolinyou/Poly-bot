"""Candidate strategies (Section 4.3). Assume none work until proven.

Every candidate runs from day one in paper as stage "research" so the system
collects realistic simulated fills for research. A strategy becomes stage "paper"
(counted toward the live gate) only after passing its backtest gate, and "live"
only after its paper gate + the Live switch. Stages are stored on each trade.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ticklock import hard_rules
from ticklock.signals.engine import Signal, State

CRACKERBOT = "crackerbot"
SQUAWK = "squawk"
# Bot families whose strategies sell before resolution (stops, take-profits): they can't go live
# while selling early is unverified on the venue (hard_rules.LIVE_EXITS_ENABLED, D68).
EXIT_BOTS = frozenset({SQUAWK})


@dataclass(frozen=True)
class StrategySpec:
    id: str
    name: str
    version: int
    description: str
    params: dict[str, Any] = field(default_factory=dict)
    bot: str = CRACKERBOT          # which bot the strategy belongs to (the UI groups by it)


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
    ensemble: dict[str, Any] | None = None   # the algorithm ensemble's latest vote (D38), or None
    now_ms: int | None = None
    research: dict[str, Any] | None = None   # the research model's latest checkpoint read, priced (D64), or None


@dataclass(frozen=True)
class Intent:
    side: str
    size_scale: float            # 1.0 = LOCKED size, CALLED uses thresholds.called_size_fraction
    reason: str
    # Set when the strategy trades on a probability other than the model's (the algorithm ensemble):
    # sizing and the edge check then use this P(UP) and these numbers, not the model's.
    p_up: float | None = None
    confidence: float | None = None
    edge: float | None = None
    price: float | None = None


def _state_scale(sig: Signal, called_fraction: float) -> float:
    return 1.0 if sig.state == State.LOCKED else called_fraction


# States in which no strategy may enter (system/risk problems, flips, settled).
NO_ENTRY = {State.HALTED, State.NO_TRADE_RISK, State.WATCHING, State.FLIPPED, State.LOCKED_AT_RISK, State.RESOLVED}
# States the early-value strategy may enter from (it uses its own confidence and edge bars).
EARLY_STATES = {State.UNDECIDED, State.LEAN, State.CALLED, State.NO_TRADE_NO_EDGE, State.LOCKED}


def may_enter(sig: Signal) -> bool:
    return sig.side is not None and sig.state not in NO_ENTRY


def decide(spec: StrategySpec, ctx: EntryContext, called_fraction: float) -> Intent | None:
    if spec.bot != CRACKERBOT:
        return None                    # other bots decide in their own module (SquawkBot: ticklock.squawk)
    sig = ctx.signal
    if sig.side is None or ctx.has_position or not may_enter(sig):
        return None
    frac_left = ctx.seconds_left / max(ctx.window_s, 1)
    p = spec.params
    if spec.id == "algo_ensemble":
        return _ensemble_intent(ctx, p, called_fraction)
    if spec.id.startswith("research_edge"):
        return _research_intent(ctx, p, called_fraction)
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


def _research_intent(ctx: EntryContext, p: dict[str, Any], called_fraction: float) -> Intent | None:
    """Buy the research model's side at one of its early checkpoints when its probability beats the
    cost + 1¢ slippage + taker fee by `min_edge` (D64). Every risk block still applies (checked in
    `decide` before this), and only windows the research found it works on."""
    r = ctx.research
    if not r or r.get("edge") is None or r.get("price") is None or ctx.horizon not in p.get("horizons", ("5m",)):
        return None
    if not all(math.isfinite(float(r[k])) for k in ("p_up", "conf", "edge", "price")):
        return None
    if ctx.now_ms is not None and ctx.now_ms - int(r.get("at", 0)) > p.get("max_age_ms", 10_000):
        return None                                   # read at its checkpoint; stale after that
    bar = float(p.get("min_edge", 0.04))
    if float(r.get("cp", 1.0)) > p.get("max_frac_elapsed", 0.25) + 1e-9 or float(r["edge"]) < bar:
        return None
    # The probability was read once, at its checkpoint, with the price of that moment (as the research
    # rule). The side must have cleared the bar then, and may not have got cheaper since: a falling
    # price would make a stale probability look like a bigger edge (D64 review).
    rp, re_ = r.get("read_price"), r.get("read_edge")
    if rp is None or re_ is None or float(re_) < bar or float(r["price"]) > float(rp) + 0.01 or float(r["price"]) < float(rp) - 0.01:
        return None
    return Intent(r["side"], called_fraction,
                  f"research model {float(r['conf']):.0%} sure at {float(r['cp']):.0%} of the window, edge "
                  f"{float(r['edge']) * 100:.1f}¢ after fee and slippage",
                  p_up=float(r["p_up"]), confidence=float(r["conf"]), edge=float(r["edge"]), price=float(r["price"]))


def _ensemble_intent(ctx: EntryContext, p: dict[str, Any], called_fraction: float) -> Intent | None:
    """Buy the algorithm ensemble's side (D38). Its own bars; every risk block that stops the other
    strategies (halts, paused trading, flips) still applies, because `decide` checked them first."""
    e = ctx.ensemble
    if not e or not e.get("usable", False) or e.get("edge") is None or e.get("price") is None:
        return None
    if not all(math.isfinite(float(e[k])) for k in ("p_up", "conf", "edge", "price")):
        return None                                   # a broken number is no vote
    if ctx.now_ms is not None and ctx.now_ms - int(e.get("at", 0)) > p.get("max_age_ms", 15_000):
        return None                                   # a stale vote is no vote
    elapsed = 1 - ctx.seconds_left / max(ctx.window_s, 1)
    if (elapsed > p.get("max_frac_elapsed", 0.5) or float(e["conf"]) < p.get("min_confidence", 0.75)
            or float(e["edge"]) < float(p.get("min_edge", 0.02)) or int(e.get("agree", 0)) < p.get("min_agree", 6)
            or float(e.get("weight_side", 0.0)) < p.get("min_weight", 0.65)):
        return None
    return Intent(e["side"], called_fraction,
                  f"algos {e['agree']}/{e['voting']} agree, {float(e['conf']):.0%} sure, edge {float(e['edge']) * 100:.1f}¢",
                  p_up=float(e["p_up"]), confidence=float(e["conf"]), edge=float(e["edge"]), price=float(e["price"]))


CRACKERBOT_SPECS: list[StrategySpec] = [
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
    StrategySpec("algo_ensemble", "Algorithm ensemble", 2,
                 "Ten algorithms (trend, oscillators, position, order flow, momentum, custom indicators, streaks, "
                 "higher timeframes, crowd drift, futures) each vote UP or DOWN from their own indicators; a "
                 "combiner fitted on the recording weighs them. Buys the ensemble's side by half-way when at "
                 "least 65% of the combined pull and 6 algos point that way, it is at least 75% sure and the edge "
                 "after fees and slippage is at least 2¢. Research shows these indicators add nothing beyond the "
                 "market price so far (D38): this collects the paper record that settles it.",
                 {"min_confidence": 0.75, "min_edge": 0.02, "max_frac_elapsed": 0.5, "min_agree": 6,
                  "min_weight": 0.65, "max_age_ms": 15_000}),
    StrategySpec("research_edge", "Research model edge", 1,
                 "The research model (market price plus the indicators that survived its screen) read at 5, 10 and "
                 "25% of a 5-minute window; buy its side when its probability beats the cost + 1¢ slippage + taker "
                 "fee by at least 4¢ at that moment, and hold to settlement. A candidate from the research's newest "
                 "unseen slice (D64), under 300 calls and not past its multiple-testing check: this paper record "
                 "decides it.",
                 {"min_edge": 0.04, "max_frac_elapsed": 0.25, "horizons": ("5m",), "max_age_ms": 10_000}),
    StrategySpec("research_edge_2c", "Research model edge (2¢ bar)", 1,
                 "As `research_edge` with a 2¢ bar: about twice the calls. The 2¢ rule was positive on both research "
                 "samples (newest slice and the walk-forward weeks, D65); this paper record decides it.",
                 {"min_edge": 0.02, "max_frac_elapsed": 0.25, "horizons": ("5m",), "max_age_ms": 10_000}),
]

# SquawkBot (D67): enters on price and time left, exits with a stop-loss. Its rules live in
# ticklock.squawk (pure, shared by the Engine and the simulator); its settings in RuntimeSettings.squawk.
SQUAWK_SPECS: list[StrategySpec] = [
    StrategySpec("squawk_cross", "SquawkBot · threshold", 1,
                 "Buy the side whose price is at least the entry threshold (default 80¢, never above 90¢) once the "
                 "window has 5 minutes or less left, if the price holds for 1.5 s on rested (non-spoof) size. "
                 "A stop sells below the trigger, never under the floor (entry − max loss per share); the rest "
                 "rides to resolution. Paper only until selling early is verified on the venue.", bot=SQUAWK),
    StrategySpec("squawk_dip", "SquawkBot · dip", 1,
                 "Arm when a side touches the touch price (default 80¢), then buy that side if it dips to the dip "
                 "price (default 70¢) in the buy window; disarm below the disarm price (60¢), at the close or after "
                 "a timeout. Same stop as the threshold mode. Dip buys fill more often on calls going wrong "
                 "(D39/D46): the report shows armed-but-unfilled markets beside the fills.", bot=SQUAWK),
]

CANDIDATES: list[StrategySpec] = CRACKERBOT_SPECS + SQUAWK_SPECS


def live_block_reason(spec_id: str) -> str | None:
    """Why a strategy may not trade live whatever its stage (hard rule), or None."""
    spec = by_id(spec_id)
    if spec is not None and spec.bot in EXIT_BOTS and not hard_rules.LIVE_EXITS_ENABLED:
        return ("SquawkBot sells before resolution, which is not verified on the venue yet "
                "(hard rule LIVE_EXITS_ENABLED is off): it stays in paper")
    return None

# Researched but not traded: maker quoting needs queue data (recorded now, evaluated in research),
# complete-set gaps can't exist on a one-book venue (DECISIONS D16), Kalshi cross-venue is off.
RESEARCH_ONLY = ["maker_quotes", "complete_set", "kalshi_cross_venue"]


def specs_for(runtime: Any) -> list[StrategySpec]:
    """The candidates with the tunable parameters from the runtime settings applied."""
    sp = runtime.strategy_params
    over: dict[str, dict[str, Any]] = {
        "late_window": {"max_frac_left": sp.late_window_max_frac_left},
        "feed_lag": {"min_lead": sp.feed_lag_min_lead, "min_book_age_ms": sp.feed_lag_min_book_age_ms},
        "cross_window": {"min_gap": sp.cross_window_min_gap},
        "favorite": {"min_price": float(sp.favorite_min_price)},
        "early_edge": {"max_frac_elapsed": sp.early_edge_max_frac_elapsed,
                       "min_confidence": sp.early_edge_min_confidence, "min_edge": float(sp.early_edge_min_edge)},
    }
    sq = getattr(runtime, "squawk", None)
    if sq is not None:      # SquawkBot: each window's settings for the mode, as the Strategies page shows them
        for sid, mode in (("squawk_cross", "cross"), ("squawk_dip", "dip")):
            keys = (("entry_min_price", "entry_max_price", "entry_max_seconds_left", "confirm_ms") if mode == "cross"
                    else ("touch_price", "touch_max_seconds_left", "dip_price", "buy_max_seconds_left",
                          "dip_disarm_price", "arm_timeout_s", "entry_order"))
            windows = {}
            for w in ("5m", "15m", "1h"):
                prof = sq.profile(w)
                if prof is None or not prof.enabled or not getattr(prof, f"{mode}_enabled"):
                    continue
                d = prof.model_dump(mode="json")
                windows[w] = {**{k: d[k] for k in ("coins", "min_seconds_left", "require_model_agree", *keys)},
                              "stop": d[f"{mode}_stop"]}
            over[sid] = {"windows": windows, "size_mode": sq.size_mode, "size_value": str(sq.size_value),
                         "max_open_positions": sq.max_open_positions}
    return [StrategySpec(c.id, c.name, c.version, c.description, {**c.params, **over.get(c.id, {})}, c.bot)
            for c in CANDIDATES]


def by_id(sid: str) -> StrategySpec | None:
    return next((s for s in CANDIDATES if s.id == sid), None)
