"""Call states (Section 5). Every market always shows exactly one state.

Priority: HALTED (system problem) → NO-TRADE: RISK → WATCHING → model states.
LOCKED is sticky: once locked the call stands until resolution (it can only become
LOCKED · AT RISK if live confidence drops). A CALLED side that reverses → FLIPPED; a call that ends
reversed is graded a loss (D36).
Every change is returned with the inputs that caused it so it can be logged.

The call and the trade gate are separate (DECISIONS D29). A risk filter (wide spread, chop,
spoof-like liquidity …) blocks *trading*: the state is NO-TRADE: RISK and no strategy may
enter. It does not silence the *call*: the signal still carries the model's call in
`call_state` (LEAN / CALLED / LOCKED …), which is recorded, shown and graded at settlement.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ticklock.config_schema import Thresholds
from ticklock.model.fairvalue import FairValue
from ticklock.venue.fees import per_contract_fee
from ticklock.venue.models import Book


class State(enum.StrEnum):
    HALTED = "HALTED"
    NO_TRADE_RISK = "NO_TRADE_RISK"
    NO_TRADE_NO_EDGE = "NO_TRADE_NO_EDGE"
    WATCHING = "WATCHING"
    UNDECIDED = "UNDECIDED"
    LEAN = "LEAN"
    CALLED = "CALLED"
    LOCKED = "LOCKED"
    LOCKED_AT_RISK = "LOCKED_AT_RISK"
    FLIPPED = "FLIPPED"
    RESOLVED = "RESOLVED"


LABELS = {
    State.HALTED: "HALTED", State.NO_TRADE_RISK: "NO-TRADE: RISK", State.NO_TRADE_NO_EDGE: "NO-TRADE: NO EDGE",
    State.WATCHING: "WATCHING", State.UNDECIDED: "UNDECIDED", State.LEAN: "LEAN", State.CALLED: "CALLED",
    State.LOCKED: "LOCKED", State.LOCKED_AT_RISK: "LOCKED · AT RISK", State.FLIPPED: "FLIPPED",
    State.RESOLVED: "RESOLVED",
}

ENTRY_STATES = {State.CALLED, State.LOCKED}
# States that are a call on a side (as opposed to a lean, a wait or a block).
CALL_STATES = {State.CALLED, State.NO_TRADE_NO_EDGE, State.FLIPPED, State.LOCKED, State.LOCKED_AT_RISK}


@dataclass
class Conditions:
    """System and market conditions evaluated before the model."""

    halt_reasons: list[str] = field(default_factory=list)        # stale feed, drift, API errors, rule text
    risk_reasons: list[str] = field(default_factory=list)        # vol spike, thin book, macro, chop


@dataclass
class Quote:
    side: str
    price: Decimal | None          # cost to buy the side (YES ask, or NO = 1 − YES bid)
    fee: Decimal | None
    edge: float | None             # calibrated p(side) − (price + fee)


def side_quotes(book: Book | None, p_up: float, theta: Decimal) -> dict[str, Quote]:
    out: dict[str, Quote] = {}
    ask = book.best_ask if book else None
    bid = book.best_bid if book else None
    if ask is not None:
        fee = per_contract_fee(ask, theta)
        out["UP"] = Quote("UP", ask, fee, p_up - float(ask + fee))
    else:
        out["UP"] = Quote("UP", None, None, None)
    if bid is not None:
        no_price = Decimal(1) - bid
        fee = per_contract_fee(bid, theta)
        out["DOWN"] = Quote("DOWN", no_price, fee, (1 - p_up) - float(no_price + fee))
    else:
        out["DOWN"] = Quote("DOWN", None, None, None)
    return out


@dataclass
class Signal:
    slug: str
    state: State
    side: str | None
    confidence: float | None           # calibrated P(called side)
    p_up: float | None
    edge: float | None                 # for the called side, per contract, after fees
    price: Decimal | None              # cost of the called side
    reason: str
    inputs: dict[str, Any]
    call_state: State | None = None    # the model's call while a risk filter blocks trading (else None)
    call_reason: str = ""

    @property
    def label(self) -> str:
        return LABELS[self.state]

    @property
    def call(self) -> State:
        """The call to show and grade: the model's state even when trading is blocked."""
        return self.call_state or self.state

    @property
    def blocked(self) -> bool:
        return self.state == State.NO_TRADE_RISK


@dataclass
class MarketCall:
    """Per-market memory: the current call and its history."""

    slug: str
    state: State = State.WATCHING
    side: str | None = None
    locked_side: str | None = None
    called_side: str | None = None
    first_side: str | None = None          # the side of the first call (CALLED, NO EDGE or LOCKED); never changes
    reversed_call: bool = False            # set at grading: the call ended on the other side (DECISIONS D36)
    call_state: State = State.WATCHING     # like state, but the model's call while trading is blocked
    history: list[tuple[int, str, str | None]] = field(default_factory=list)   # (ms, state, side)
    # how long the leading side has held the call bar and the flip bar (anti-flip, D62)
    lead_side: str | None = None
    lead_called_since_ms: int | None = None
    lead_flip_since_ms: int | None = None


def evaluate(call: MarketCall, *, now_ms: int, fv: FairValue | None, p_cal_up: float | None,
             book: Book | None, theta: Decimal, cond: Conditions, th: Thresholds) -> Signal:
    """Compute the next signal for one market (pure function of inputs + call memory)."""
    slug = call.slug
    inputs: dict[str, Any] = {"phase": fv.phase if fv else None, "z": fv.z if fv else None,
                              "p_model": fv.p_up if fv else None, "p_cal": p_cal_up,
                              "halt": cond.halt_reasons, "risk": cond.risk_reasons,
                              "bid": str(book.best_bid) if book and book.best_bid is not None else None,
                              "ask": str(book.best_ask) if book and book.best_ask is not None else None}

    if cond.halt_reasons:
        return Signal(slug, State.HALTED, None, None, p_cal_up, None, None, "; ".join(cond.halt_reasons), inputs)

    locked = call.locked_side is not None
    if fv is None or p_cal_up is None or fv.phase in ("pre_open", "open_unknown"):
        if locked:
            if cond.risk_reasons:       # the final call stands; trading stays blocked
                return Signal(slug, State.NO_TRADE_RISK, call.locked_side, None, p_cal_up, None, None,
                              "; ".join(cond.risk_reasons), inputs, call_state=State.LOCKED,
                              call_reason="locked call stands (waiting for data)")
            return Signal(slug, State.LOCKED, call.locked_side, None, p_cal_up, None, None,
                          "locked call stands (waiting for data)", inputs)
        return Signal(slug, State.WATCHING, None, None, p_cal_up, None, None,
                      "window not open yet" if fv and fv.phase == "pre_open" else "gathering data", inputs)

    side = "UP" if p_cal_up >= 0.5 else "DOWN"
    conf = max(p_cal_up, 1 - p_cal_up)
    quotes = side_quotes(book, p_cal_up, theta)
    inputs.update({"conf": conf, "edge_up": quotes["UP"].edge, "edge_down": quotes["DOWN"].edge})

    _track_lead(call, side, conf, now_ms, th)
    model = _model_signal(call, slug, side, conf, p_cal_up, quotes, fv, th, inputs, now_ms)
    if cond.risk_reasons:
        # Trading is blocked; the call itself is still made, recorded and graded.
        return Signal(slug, State.NO_TRADE_RISK, model.side, model.confidence, p_cal_up, model.edge, model.price,
                      "; ".join(cond.risk_reasons), inputs, call_state=model.state, call_reason=model.reason)
    return model


def flip_bar(th: Thresholds) -> float:
    """Confidence the other side needs to reverse a call: never below the call bar itself."""
    return max(th.called, th.flip_confidence)


def _track_lead(call: MarketCall, side: str, conf: float, now_ms: int, th: Thresholds) -> None:
    """Since when the leading side has stayed at or above the call bar and the flip bar."""
    if side != call.lead_side:
        call.lead_side, call.lead_called_since_ms, call.lead_flip_since_ms = side, None, None
    if conf < th.called:
        call.lead_called_since_ms = None
    elif call.lead_called_since_ms is None:
        call.lead_called_since_ms = now_ms
    if conf < flip_bar(th):
        call.lead_flip_since_ms = None
    elif call.lead_flip_since_ms is None:
        call.lead_flip_since_ms = now_ms


def _held(since_ms: int | None, now_ms: int, hold_s: int) -> bool:
    return since_ms is not None and now_ms - since_ms >= hold_s * 1000


def _model_signal(call: MarketCall, slug: str, side: str, conf: float, p_cal_up: float, quotes: dict[str, Quote],
                  fv: FairValue, th: Thresholds, inputs: dict[str, Any], now_ms: int = 0) -> Signal:
    """The model's call from confidence, distance and price alone (no risk filters)."""
    q = quotes[side]
    # Sticky LOCKED handling first: the call stands no matter what.
    if call.locked_side is not None:
        lconf = p_cal_up if call.locked_side == "UP" else 1 - p_cal_up
        lq = quotes[call.locked_side or "UP"]
        if lconf >= th.locked_confidence:
            return Signal(slug, State.LOCKED, call.locked_side, lconf, p_cal_up, lq.edge, lq.price,
                          "final call holds", inputs)
        return Signal(slug, State.LOCKED_AT_RISK, call.locked_side, lconf, p_cal_up, lq.edge, lq.price,
                      f"live confidence fell to {lconf:.1%} (below {th.locked_confidence:.0%})", inputs)

    z = abs(fv.z) if fv.z is not None else 0.0
    if conf >= th.locked_confidence and z >= th.locked_sigma:
        return Signal(slug, State.LOCKED, side, conf, p_cal_up, q.edge, q.price,
                      f"{conf:.1%} with the index {z:.1f}σ from the price to beat", inputs)

    # A previous CALLED side that now points the other way is a flip — once the other side has reached
    # the flip bar and held it long enough (D62; by default: the call bar, at once).
    if call.called_side and call.called_side != side and conf >= th.called:
        if conf >= flip_bar(th) and _held(call.lead_flip_since_ms, now_ms, th.flip_hold_s):
            return Signal(slug, State.FLIPPED, side, conf, p_cal_up, q.edge, q.price,
                          f"call reversed from {call.called_side} to {side}", inputs)
        return Signal(slug, State.LEAN, side, conf, p_cal_up, q.edge, q.price,
                      f"{side} leads, not yet a flip from {call.called_side} (needs {flip_bar(th):.0%} held "
                      f"{th.flip_hold_s} s)", inputs)
    if call.called_side is None and conf >= th.called and not _held(call.lead_called_since_ms, now_ms, th.call_hold_s):
        return Signal(slug, State.LEAN, side, conf, p_cal_up, q.edge, q.price,
                      f"above the call bar, confirming ({th.call_hold_s} s)", inputs)

    still_called = call.called_side == side and conf >= th.called_exit
    if conf >= th.called or still_called:
        if q.edge is not None and q.edge >= float(th.min_edge):
            return Signal(slug, State.CALLED, side, conf, p_cal_up, q.edge, q.price, "above the entry threshold", inputs)
        why = "no ask/bid to trade" if q.edge is None else f"edge {q.edge * 100:.1f}¢ < {float(th.min_edge) * 100:.0f}¢"
        return Signal(slug, State.NO_TRADE_NO_EDGE, side, conf, p_cal_up, q.edge, q.price,
                      f"direction clear but the price already reflects it ({why})", inputs)
    if conf >= th.lean:
        return Signal(slug, State.LEAN, side, conf, p_cal_up, q.edge, q.price, "bias below the entry threshold", inputs)
    return Signal(slug, State.UNDECIDED, side, conf, p_cal_up, q.edge, q.price, "near 50/50", inputs)


def apply(call: MarketCall, sig: Signal, now_ms: int) -> bool:
    """Update call memory; returns True when the visible state or side changed (log it)."""
    changed = sig.state != call.state or sig.side != call.side
    eff = sig.call                      # the model's call, also while a risk filter blocks trading
    lock_states = (State.LOCKED, State.LOCKED_AT_RISK)
    if eff in lock_states and call.call_state in lock_states and eff != call.call_state:
        changed = True                  # a final call going at risk (or recovering) is logged while blocked too
    if eff == State.LOCKED and call.locked_side is None:
        call.locked_side = sig.side
        changed = True                  # a call made while blocked is logged too
    if eff in (State.CALLED, State.NO_TRADE_NO_EDGE, State.FLIPPED) and sig.side:
        changed = changed or call.called_side != sig.side
        call.called_side = sig.side
    if call.first_side is None:
        call.first_side = call.called_side or call.locked_side
    call.state, call.side = sig.state, sig.side
    if eff not in (State.HALTED, State.WATCHING):
        call.call_state = eff           # a halt or a data gap does not erase what the call was
    if changed:
        call.history.append((now_ms, eff.value if sig.blocked and eff in CALL_STATES else sig.state.value, sig.side))
    return changed


def resolve(call: MarketCall, outcome: str | None, now_ms: int) -> tuple[str | None, str]:
    """Grade the final call: (side graded, WIN/LOSS/VOID).

    A call that reversed and never came back is a LOSS, even when the side it ended on won
    (DECISIONS D36): the first call was wrong, and switching to the winner later does not make it
    right. A call that flipped and flipped back is graded on its side as before."""
    graded_side = call.locked_side or call.called_side
    call.reversed_call = bool(graded_side and call.first_side and graded_side != call.first_side)
    if outcome is None:
        result = "VOID"
    elif graded_side is None:
        result = "VOID"          # no call was made
    elif call.reversed_call:
        result = "LOSS"
    else:
        result = "WIN" if graded_side == outcome else "LOSS"
    call.state, call.side = State.RESOLVED, graded_side
    call.history.append((now_ms, State.RESOLVED.value, graded_side))
    return graded_side, result
