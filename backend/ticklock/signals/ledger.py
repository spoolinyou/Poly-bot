"""Call ledger: every market's calls, how confident the bot was, when, at what price — and
whether it was right. One row per settled market (table call_records).

Call types recorded (each with side, confidence, fraction of the window elapsed, and the
cost of buying that side at that moment):
  cp10 … cp90  the model's read at 10/25/50/75/90% of the window ("how early can we trust it")
  lean         first time the bias reached LEAN
  called       first time confidence reached the CALLED bar (traded or not: CALLED or NO EDGE)
  locked       the LOCKED call (sticky)
  final        the call graded at settlement (locked side, else the last called side). If that is
               not the side first called — it reversed and never came back — it is graded wrong
               whatever the outcome, and carries `flipped_from` (DECISIONS D36)

A call counts whether or not a risk filter was blocking trading at that moment (DECISIONS D29):
each read carries `blocked` so tradeable and blocked calls can be told apart.

A read is "right" when its side equals the outcome. The break-even accuracy of a read is
its price plus the taker fee: buying that side at that moment made money on average only if
accuracy > break-even (backtests and paper fills include slippage; this ledger does not).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ticklock.signals.engine import Signal, State
from ticklock.venue.fees import per_contract_fee
from ticklock.venue.models import Book

CHECKPOINTS: tuple[tuple[str, float], ...] = (("cp10", 0.10), ("cp25", 0.25), ("cp50", 0.50), ("cp75", 0.75),
                                              ("cp90", 0.90))
FIRSTS: dict[State, str] = {State.LEAN: "lean", State.CALLED: "called", State.NO_TRADE_NO_EDGE: "called",
                            State.LOCKED: "locked", State.LOCKED_AT_RISK: "locked"}
CALLED_STATES = {State.CALLED, State.NO_TRADE_NO_EDGE, State.FLIPPED}
TYPE_ORDER = ["cp10", "cp25", "cp50", "cp75", "cp90", "lean", "called", "locked", "final",
              "e_cp10", "e_cp25", "e_cp50", "e_cp75", "e_cp90", "e_lean", "e_called"]
TYPE_LABEL = {"cp10": "Read at 10% of window", "cp25": "Read at 25%", "cp50": "Read at 50%",
              "cp75": "Read at 75%", "cp90": "Read at 90%", "lean": "First LEAN", "called": "First CALLED",
              "locked": "LOCKED", "final": "Final call (graded)",
              # the algorithm ensemble (D38): 7 algos over indicator groups, combined; no price input
              "e_cp10": "Algos at 10% of window", "e_cp25": "Algos at 25%", "e_cp50": "Algos at 50%",
              "e_cp75": "Algos at 75%", "e_cp90": "Algos at 90%", "e_lean": "Algos' first lean",
              "e_called": "Algos' first call"}


def side_price(book: Book | None, side: str) -> Decimal | None:
    """Cost of buying a side now: YES ask for UP, 1 − YES bid for DOWN."""
    if book is None:
        return None
    if side == "UP":
        return book.best_ask
    return (Decimal(1) - book.best_bid) if book.best_bid is not None else None


def read(side: str, conf: float, p_up: float | None, price: Decimal | None, frac: float, state: str,
         theta: Decimal | None = None, blocked: str = "") -> dict[str, Any]:
    fee = per_contract_fee(price, theta) if price is not None and theta is not None else None
    out = {"side": side, "conf": round(conf, 5), "p_up": None if p_up is None else round(p_up, 5),
           "price": None if price is None else float(price), "fee": None if fee is None else float(fee),
           "frac": round(frac, 4), "state": state}
    if blocked:
        out["blocked"] = blocked[:200]      # why trading was blocked when the call was made
    return out


@dataclass
class CallLedger:
    """Per-market accumulator, fed every Engine tick while the window is open."""

    observed_from: float | None = None     # fraction of the window when the Engine first saw it
    reads: dict[str, dict[str, Any]] = field(default_factory=dict)
    flips: int = 0
    last_call: dict[str, Any] | None = None   # the read when the called side last changed (the final call's own read)
    e_observed_from: float | None = None   # when the algorithm ensemble first voted on this window

    def observe(self, sig: Signal, frac: float, book: Book | None, theta: Decimal | None) -> None:
        if frac < 0 or frac > 1:
            return
        if self.observed_from is None:
            self.observed_from = frac
        if sig.call == State.FLIPPED:
            self.flips += 1
        blocked = sig.reason if sig.blocked else ""
        p = sig.p_up
        if p is None:
            return
        lean_side = "UP" if p >= 0.5 else "DOWN"
        conf = max(p, 1 - p)
        for key, cp in CHECKPOINTS:
            # only a read taken as the checkpoint passes counts (an Engine started later can't backdate it)
            if key not in self.reads and frac >= cp and self.observed_from <= cp:
                self.reads[key] = read(lean_side, conf, p, side_price(book, lean_side), frac, sig.call.value, theta,
                                       blocked)
        kind = FIRSTS.get(sig.call)
        if not sig.side:
            return
        c = sig.confidence if sig.confidence is not None else conf
        if kind and kind not in self.reads:
            self.reads[kind] = read(sig.side, c, p, side_price(book, sig.side), frac, sig.call.value, theta, blocked)
        if sig.call in CALLED_STATES and (self.last_call is None or self.last_call["side"] != sig.side):
            self.last_call = read(sig.side, c, p, side_price(book, sig.side), frac, sig.call.value, theta, blocked)

    def observe_ensemble(self, vote: dict[str, Any], frac: float, book: Book | None, theta: Decimal | None,
                         called_bar: float, lean_bar: float, late: float = 0.05) -> None:
        """The algorithm ensemble's reads (D38): at each checkpoint, and the first time it reaches the
        LEAN and CALLED bars. Graded like the model's own reads, so the two can be compared. A checkpoint
        read counts only if the ensemble was already voting before the checkpoint and the read comes at
        most `late` (a share of the window) after it."""
        if frac < 0 or frac > 1:
            return
        if self.e_observed_from is None:
            self.e_observed_from = frac
        side, conf, p = vote["side"], float(vote["conf"]), float(vote["p_up"])
        price = side_price(book, side)
        extra = {"agree": vote.get("agree"), "voting": vote.get("voting")}
        for key, cp in CHECKPOINTS:
            k = f"e_{key}"
            if k not in self.reads and frac >= cp and self.e_observed_from <= cp and frac - cp <= late:
                self.reads[k] = {**read(side, conf, p, price, frac, "ENSEMBLE", theta), **extra}
        for k, bar in (("e_lean", lean_bar), ("e_called", called_bar)):
            if k not in self.reads and conf >= bar:
                self.reads[k] = {**read(side, conf, p, price, frac, "ENSEMBLE", theta), **extra}

    def row(self, *, outcome: str | None, result: str, final_side: str | None, final_state: str,
            final_conf: float | None, first_side: str | None = None) -> dict[str, Any]:
        reads = dict(self.reads)
        if final_side:
            # the final call's own read: the lock if it is on that side, else the moment the call last
            # changed to that side (after a flip that is not the first CALLED read — that was the other side)
            src = next((r for r in (reads.get("locked"), self.last_call, reads.get("called"))
                        if r is not None and r.get("side") == final_side), None)
            reads["final"] = {**(src or {}), "side": final_side, "state": final_state,
                              "conf": round(final_conf, 5) if final_conf is not None else (src or {}).get("conf")}
        for r in reads.values():
            r["right"] = None if outcome is None else r.get("side") == outcome
        mark_reversed(reads, first_side, final_side, outcome)
        return {"outcome": outcome, "result": result, "final_side": final_side, "final_state": final_state,
                "observed_from": None if self.observed_from is None else round(self.observed_from, 4),
                "flips": self.flips, "reads": reads}


def mark_reversed(reads: dict[str, dict[str, Any]], first_side: str | None, final_side: str | None,
                  outcome: str | None) -> bool:
    """A call that ended on the other side from where it started is graded wrong (DECISIONS D36).
    Marks the final read (`flipped_from`, `right` = False) and says whether it applied. The other
    reads keep their own right/wrong: the first call and the lock are each judged on their side."""
    final = reads.get("final")
    if not (final and first_side and final_side and first_side != final_side):
        return False
    final["flipped_from"] = first_side
    if outcome is not None:
        final["right"] = False
    return True


def history_reads(events: list[tuple[float, str, str | None, float | None, float | None]],
                  outcome: str | None, theta: Decimal | None = None) -> dict[str, dict[str, Any]]:
    """Rebuild first LEAN / CALLED / LOCKED from logged state changes (frac, state, side, conf, price).
    Checkpoint reads can't be rebuilt from state changes, so history rows have none."""
    reads: dict[str, dict[str, Any]] = {}
    for frac, state, side, conf, price in events:
        try:
            kind = FIRSTS.get(State(state))
        except ValueError:
            continue
        if kind and kind not in reads and side and conf is not None:
            fee = (float(per_contract_fee(Decimal(str(price)), theta))
                   if price is not None and theta is not None else None)
            reads[kind] = {"side": side, "conf": round(float(conf), 5), "p_up": None,
                           "price": None if price is None else float(price), "fee": fee,
                           "frac": round(frac, 4), "state": state}
    for r in reads.values():
        r["right"] = None if outcome is None else r["side"] == outcome
    return reads


FIRST_SIDE_STATES = {State.CALLED, State.NO_TRADE_NO_EDGE, State.FLIPPED, State.LOCKED, State.LOCKED_AT_RISK}


def reads_from_log(events: list[tuple[int, str, str | None, float | None, float | None]], window_start_ms: int,
                   window_end_ms: int, theta: Decimal | None = None
                   ) -> tuple[dict[str, dict[str, Any]], int, str | None, dict[str, Any] | None]:
    """A window's grading memory rebuilt from its logged call changes, for an Engine that joined the
    window late (a restart) — without it the window was graded from the calls made after the restart
    (owner's report 2026-11-27: BTC 15 min 12:00 CALLED DOWN, restarted, LOCKED UP, counted a win).

    events: (ts ms, the call — the logged `inputs.call` when a risk filter paused trading, else the
    state —, side, confidence, market price), oldest first. Returns (first lean / called / locked reads,
    flips, the first called side, the read when the called side last changed)."""
    span = max(1, window_end_ms - window_start_ms)
    rows = [((ts - window_start_ms) / span, state, side, conf, price) for ts, state, side, conf, price in events
            if 0 <= ts - window_start_ms <= span]
    reads = history_reads(rows, None, theta)
    for r in reads.values():
        r["restored"] = True                     # rebuilt from the log, not observed by this Engine
    flips = sum(1 for _, state, *_ in rows if state == State.FLIPPED.value)
    first_side: str | None = None
    last_call: dict[str, Any] | None = None
    for frac, state, side, conf, price in rows:
        try:
            st = State(state)
        except ValueError:
            continue
        if side and first_side is None and st in FIRST_SIDE_STATES:
            first_side = side
        if side and st in CALLED_STATES and (last_call is None or last_call["side"] != side):
            last_call = {"side": side, "conf": None if conf is None else round(float(conf), 5), "p_up": None,
                         "price": price, "fee": None, "frac": round(frac, 4), "state": state, "restored": True}
    return reads, flips, first_side, last_call


def merge_restored(reads: dict[str, dict[str, Any]], restored: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Keep, for each of lean / called / locked, whichever read came first in the window."""
    out = dict(reads)
    for kind in ("lean", "called", "locked"):
        h, cur = restored.get(kind), out.get(kind)
        if h is not None and (cur is None or float(h["frac"]) < float(cur.get("frac") or 1.0)):
            out[kind] = dict(h)
    return out
