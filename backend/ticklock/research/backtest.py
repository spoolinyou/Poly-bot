"""Backtester (Section 4.3): no lookahead; latency, partial fills, fees and slippage.

Decision data at time t uses only what was known at t. Fills happen later:
* recorded data (our 1 s index + book snapshots): the book seen ≥ 300 ms after t,
  walked level by level (partial fills) at the strategy's limit;
* venue backfill (1-minute prices, no depth): the worse of the ask at t and at the
  next point (latency/adverse-selection haircut) plus one tick, full fill assumed.
Fees use the venue formula with banker's rounding. Each trade risks a fixed $5 so
results are comparable across strategies (returns are per $ risked).
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from ticklock.config_schema import Thresholds
from ticklock.model.calibration import Calibrator
from ticklock.model.fairvalue import FairValueInputs, fair_value
from ticklock.model.rawindex import raw_from_a
from ticklock.research.spotpath import SpotRead
from ticklock.signals.engine import Conditions, MarketCall, State, apply, evaluate, resolve
from ticklock.signals.ledger import CallLedger
from ticklock.strategies import CRACKERBOT_SPECS, EntryContext, StrategySpec, decide, may_enter
from ticklock.venue.fees import MAKER_FEE, exact_fee, round_fee
from ticklock.venue.models import Book, Level

STAKE = Decimal("5")
TICK = Decimal("0.01")


@dataclass
class Snapshot:
    t: int                                  # unix seconds of the decision
    a_value: float                          # venue settlement statistic at t
    yes_ask: Decimal | None
    yes_bid: Decimal | None
    book: Book | None = None                # full book when recorded
    # recorded markets only (D76): the Engine's spot read at t, and how long best bid/ask had been unchanged
    spot: SpotRead | None = None
    book_age_ms: float | None = None


@dataclass
class MarketData:
    slug: str
    asset: str
    horizon: str
    open_s: int
    close_s: int
    decimals: int
    ptb: Decimal
    outcome: str                            # UP | DOWN
    theta: Decimal
    fidelity: str                           # recorded | backfill
    snapshots: list[Snapshot] = field(default_factory=list)
    a_hist: dict[int, float] = field(default_factory=dict)   # A by second (1 s or minute marks)


@dataclass
class SimTrade:
    strategy: str
    slug: str
    asset: str
    horizon: str
    t: int
    side: str
    state: str
    p_entry: float
    price: Decimal
    contracts: Decimal
    fee: Decimal
    slippage: Decimal
    pnl: Decimal
    win: bool
    fidelity: str


def sigma_from_hist(a_hist: dict[int, float], t: int, fidelity: str) -> float | None:
    """Per-second σ of the raw index from A history before t."""
    if fidelity == "recorded":
        secs = [s for s in range(t - 1800, t + 1) if s in a_hist]
        diffs = [a_hist[s] - a_hist[s - 1] for s in secs if s - 1 in a_hist]
        if len(diffs) < 120:
            return None
        return math.sqrt(60.0 * sum(d * d for d in diffs) / len(diffs))
    mins = sorted(s for s in a_hist if t - 7200 <= s <= t)
    diffs = [a_hist[b] - a_hist[a] for a, b in itertools.pairwise(mins) if b - a == 60]
    if len(diffs) < 20:
        return None
    return math.sqrt(sum(d * d for d in diffs) / len(diffs) / 40.0)   # Var(ΔA over 60 s) = 40σ²


@dataclass(frozen=True)
class EntryPolicy:
    """How an entry is placed after a call.

    take    — buy now at the ask (IOC), the original behaviour.
    patient — rest a limit buy at min(ask at the call − discount, price_cap) and wait up to
              max_wait_s for the market to come down to it. Cancelled if the call drops below
              CALLED or flips, a risk condition appears, or fewer than min_seconds_left remain.
    A resting buy fills only when the ask trades *through* the limit by `through_ticks`
    (queue-position haircut) and fills at the limit price, never better.
    """
    mode: str = "take"
    discount: Decimal = Decimal("0")
    price_cap: Decimal = Decimal("0.99")
    max_wait_s: int = 180
    min_seconds_left: int = 30
    through_ticks: int = 1

    def label(self) -> str:
        if self.mode == "take":
            return "take"
        return (f"patient d={self.discount} cap={self.price_cap} wait={self.max_wait_s}s "
                f"min_left={self.min_seconds_left}s")


TAKE = EntryPolicy()


@dataclass
class Pending:
    spec_id: str
    t0: int
    side: str
    state: str
    p_entry: float
    limit: Decimal
    usd: Decimal


@dataclass
class MissedCall:
    strategy: str
    slug: str
    side: str
    win: bool              # would the call have won?
    reason: str            # timeout | downgraded | flipped | risk | too_late | window_end


def _side_ask(snap: Snapshot, side: str) -> Decimal | None:
    if side == "UP":
        return snap.yes_ask
    return (1 - snap.yes_bid) if snap.yes_bid is not None else None


def _book_for(snap: Snapshot) -> Book:
    if snap.book is not None:
        return snap.book
    bids = [Level(snap.yes_bid, Decimal(10_000))] if snap.yes_bid is not None else []
    asks = [Level(snap.yes_ask, Decimal(10_000))] if snap.yes_ask is not None else []
    return Book("", bids, asks, "MARKET_STATE_OPEN", None, snap.t * 1000)


def _fill(md: MarketData, side: str, i: int, contracts_usd: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal] | None:
    """Return (avg price side-terms, contracts, fee, slippage$) or None if nothing fills."""
    snap = md.snapshots[i]
    later = md.snapshots[i + 1] if i + 1 < len(md.snapshots) else None
    if md.fidelity == "recorded":
        nxt = next((s for s in md.snapshots[i + 1:] if s.t * 1000 >= snap.t * 1000 + 300), snap)
        book = _book_for(nxt)
        levels = list(book.asks) if side == "UP" else [Level(1 - lv.price, lv.qty) for lv in book.bids]
        if not levels:
            return None
        quote = (snap.yes_ask if side == "UP" else (1 - snap.yes_bid if snap.yes_bid is not None else None))
        if quote is None:
            return None
        limit = quote + 2 * TICK
        left, paid, qty = contracts_usd / (quote + exact_fee(Decimal(1), quote, md.theta)), Decimal(0), Decimal(0)
        for lv in levels:
            if lv.price > limit or left <= 0:
                break
            take = min(lv.qty, left)
            paid += take * lv.price
            qty += take
            left -= take
        if qty <= 0:
            return None
        avg = paid / qty
        fee = round_fee(exact_fee(qty, avg, md.theta))
        return avg, qty, fee, (avg - quote) * qty
    # backfill: worse of now and the next point, plus one tick
    def price_at(s: Snapshot) -> Decimal | None:
        if side == "UP":
            return s.yes_ask
        return (1 - s.yes_bid) if s.yes_bid is not None else None
    p_now = price_at(snap)
    if p_now is None:
        return None
    p_next = price_at(later) if later is not None and later.t - snap.t <= 90 else None
    px = max(p_now, p_next if p_next is not None else p_now) + TICK
    if px >= 1:
        return None
    qty = (contracts_usd / (px + exact_fee(Decimal(1), px, md.theta))).quantize(Decimal("0.01"))
    fee = round_fee(exact_fee(qty, px, md.theta))
    return px, qty, fee, (px - p_now) * qty


def simulate_market(md: MarketData, th: Thresholds, cal: Calibrator, specs: list[StrategySpec],
                    siblings: dict[tuple[str, int], dict[int, tuple[float, float]]] | None = None,
                    sample_preds: list[tuple[float, int, str]] | None = None,
                    ledger_out: list[dict[str, Any]] | None = None,
                    entry: EntryPolicy = TAKE, missed: list[MissedCall] | None = None) -> list[SimTrade]:
    """Run every strategy over one settled market; return its simulated trades. With ledger_out,
    also append the market's call-ledger row (same call types as the live ledger)."""
    trades: list[SimTrade] = []
    call = MarketCall(md.slug)
    ledger = CallLedger() if ledger_out is not None else None
    taken: set[str] = set()
    pending: dict[str, Pending] = {}
    outcome_up = 1 if md.outcome == "UP" else 0
    for i, snap in enumerate(md.snapshots):
        if snap.t < md.open_s or snap.t >= md.close_s - 1:
            continue
        sigma = sigma_from_hist(md.a_hist, snap.t, md.fidelity)
        if sigma is None:
            continue
        a_series = {s: v for s, v in md.a_hist.items() if snap.t - 180 <= s <= snap.t}
        a_series[snap.t] = snap.a_value
        raw = raw_from_a(a_series, snap.t) if md.fidelity == "recorded" else _raw_from_minutes(md.a_hist, snap.t)
        fv = fair_value(FairValueInputs(now_s=snap.t + 0.5, open_s=md.open_s, close_s=md.close_s,
                                        decimals=md.decimals, price_to_beat=md.ptb, a_series=a_series,
                                        raw_now=raw, raw_past={}, sigma=sigma, est_error=sigma * 3))
        p_cal = cal.apply(fv.p_up, md.horizon)
        if sample_preds is not None and i % 5 == 0:
            sample_preds.append((fv.p_up, outcome_up, md.horizon))
        book = _book_for(snap)
        cond = Conditions()
        if book.spread is not None and book.spread > th.max_spread:
            cond.risk_reasons.append("wide spread")
        if book.best_bid is None or book.best_ask is None:
            cond.risk_reasons.append("one-sided book")
        sig = evaluate(call, now_ms=snap.t * 1000, fv=fv, p_cal_up=p_cal, book=book, theta=md.theta,
                       cond=cond, th=th)
        apply(call, sig, snap.t * 1000)
        if ledger is not None:
            ledger.observe(sig, (snap.t - md.open_s) / max(1, md.close_s - md.open_s), book, md.theta)
        for sid, po in list(pending.items()):
            why = None
            if sig.side != po.side and sig.side is not None and sig.state in (State.CALLED, State.LOCKED):
                why = "flipped"
            elif sig.state not in (State.CALLED, State.LOCKED) or sig.side != po.side:
                why = "downgraded"
            elif cond.risk_reasons:
                why = "risk"
            elif snap.t - po.t0 > entry.max_wait_s:
                why = "timeout"
            elif md.close_s - snap.t < entry.min_seconds_left:
                why = "too_late"
            if why is None:
                ask = _side_ask(snap, po.side)
                if ask is not None and ask <= po.limit - entry.through_ticks * TICK:
                    qty = (po.usd / po.limit).quantize(Decimal("0.01"))
                    fee = MAKER_FEE         # a resting buy that the ask trades into is a maker fill
                    win = po.side == md.outcome
                    pnl = (qty if win else Decimal(0)) - po.limit * qty - fee
                    trades.append(SimTrade(sid, md.slug, md.asset, md.horizon, snap.t, po.side, po.state, po.p_entry,
                                           po.limit, qty, fee, Decimal(0), pnl, win, md.fidelity))
                    del pending[sid]
                continue
            if missed is not None:
                missed.append(MissedCall(sid, md.slug, po.side, po.side == md.outcome, why))
            del pending[sid]
        if not may_enter(sig) or sig.side is None:
            continue
        gap = None
        if siblings is not None:
            mid = float(book.mid) if book.mid is not None else None
            sib = siblings.get((md.asset, md.close_s), {})
            others = [(p, m) for slug_t, (p, m) in sib.items() if slug_t != hash(md.slug) and mid is not None]
            if others and mid is not None:
                gaps = [(fv.p_up - p) - (mid - m) for p, m in others]
                gap = max(gaps) if sig.side == "UP" else max(-g for g in gaps)
        p_spot = p_index = None
        if (snap.spot is not None and sig.state in (State.CALLED, State.LOCKED)
                and any(sp.id == "feed_lag" and sp.id not in taken for sp in specs)):
            p_spot, p_index = feed_lag_inputs(md, snap, fv, a_series, raw, sigma)    # only feed_lag reads them
        for spec in specs:
            if spec.id in taken:
                continue
            ectx = EntryContext(sig, md.horizon, md.close_s - snap.t, md.close_s - md.open_s, False,
                                p_spot, p_index, snap.book_age_ms, gap)
            intent = decide(spec, ectx, th.called_size_fraction)
            if intent is None:
                continue
            if entry.mode == "patient":
                quote = _side_ask(snap, sig.side)
                if quote is None:
                    continue
                limit = min(quote - entry.discount, entry.price_cap).quantize(TICK)
                if limit < TICK or md.close_s - snap.t < entry.min_seconds_left:
                    continue
                pending[spec.id] = Pending(spec.id, snap.t, sig.side, sig.state.value, sig.confidence or 0.0, limit,
                                           STAKE * Decimal(str(intent.size_scale)))
                taken.add(spec.id)      # one order per strategy per market, filled or not
                continue
            filled = _fill(md, sig.side, i, STAKE * Decimal(str(intent.size_scale)))
            if filled is None:
                continue
            avg, qty, fee, slip = filled
            win = (sig.side == md.outcome)
            pnl = (qty if win else Decimal(0)) - avg * qty - fee
            trades.append(SimTrade(spec.id, md.slug, md.asset, md.horizon, snap.t, sig.side, sig.state.value,
                                   sig.confidence or 0.0, avg, qty, fee, slip, pnl, win, md.fidelity))
            taken.add(spec.id)
    if missed is not None:
        missed.extend(MissedCall(sid, md.slug, po.side, po.side == md.outcome, "window_end") for sid, po in pending.items())
    if ledger is not None and ledger_out is not None:
        final_state = call.call_state.value            # before resolve() marks it RESOLVED
        final_side, result = resolve(call, md.outcome, md.close_s * 1000)
        conf = (ledger.reads.get("locked") or ledger.reads.get("called") or {}).get("conf")
        ledger_out.append({"slug": md.slug, "asset": md.asset, "horizon": md.horizon,
                           **ledger.row(outcome=md.outcome, result=result, final_side=final_side,
                                        final_state=final_state, final_conf=conf, first_side=call.first_side)})
    return trades


def feed_lag_inputs(md: MarketData, snap: Snapshot, fv: Any, a_series: dict[int, float], raw: float | None,
                    sigma: float) -> tuple[float | None, float | None]:
    """(P(UP) from the spot-reconstructed index, P(UP) from the index alone) as the Engine's `_fair` gives
    them, or (None, None) without a spot read (backfill, or no composite that second: the Engine's
    spot value then equals the index one, so `feed_lag` can't fire either). D76."""
    sp = snap.spot
    if sp is None:
        return None, None

    def fair(raw_now: float | None, raw_past: dict[int, float], err: float) -> float:
        return fair_value(FairValueInputs(now_s=snap.t + 0.5, open_s=md.open_s, close_s=md.close_s,
                                          decimals=md.decimals, price_to_beat=md.ptb, a_series=a_series,
                                          raw_now=raw_now, raw_past=raw_past, sigma=sigma, est_error=err)).p_up
    # use_spot=False: the A-only estimate, its error at least 3σ or the estimator's tracking error
    err_idx = max(sp.err, sigma * 3)
    p_index = fv.p_up if err_idx == sigma * 3 else fair(raw, {}, err_idx)
    return fair(sp.raw_now, sp.raw_past, sp.err), p_index


def _raw_from_minutes(a_hist: dict[int, float], t: int) -> float | None:
    mins = sorted(s for s in a_hist if t - 600 <= s <= t)
    if len(mins) < 3:
        return a_hist.get(t)
    x0, x1 = mins[-3], mins[-1]
    slope = (a_hist[x1] - a_hist[x0]) / (x1 - x0)
    return a_hist[mins[-1]] + 29.5 * slope


def purged_walk_forward(markets: list[MarketData], folds: int = 4, holdout_frac: float = 0.2
                        ) -> tuple[list[list[MarketData]], list[MarketData]]:
    """Time-ordered folds with purge/embargo, plus an untouched holdout at the end."""
    ms = sorted(markets, key=lambda m: m.close_s)
    if not ms:
        return [], []
    cut = int(len(ms) * (1 - holdout_frac))
    dev, hold = ms[:cut], ms[cut:]
    if dev and hold:
        boundary = dev[-1].close_s
        hold = [m for m in hold if m.open_s >= boundary]          # purge windows overlapping the cut
    size = max(1, len(dev) // folds)
    out: list[list[MarketData]] = []
    for k in range(folds):
        chunk = dev[k * size:(k + 1) * size] if k < folds - 1 else dev[k * size:]
        if k > 0 and chunk:
            prev_end = out[-1][-1].close_s if out and out[-1] else 0
            chunk = [m for m in chunk if m.open_s >= prev_end]     # embargo: no overlap with the previous fold
        if chunk:
            out.append(chunk)
    return out, hold


def fit_isotonic(preds: list[tuple[float, int, str]]) -> dict[str, list[list[float]]]:
    """Isotonic calibration knots overall ('*') and per horizon with ≥ 400 samples."""
    from sklearn.isotonic import IsotonicRegression
    groups: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for p, y, h in preds:
        groups["*"].append((p, y))
        groups[h].append((p, y))
    out: dict[str, list[list[float]]] = {}
    for h, rows in groups.items():
        if len(rows) < (400 if h != "*" else 200):
            continue
        xs = [r[0] for r in rows]
        ys = [r[1] for r in rows]
        iso = IsotonicRegression(y_min=0.001, y_max=0.999, out_of_bounds="clip").fit(xs, ys)
        grid = [i / 50 for i in range(51)]
        vals = iso.predict(grid)
        out[h] = [[g, float(v)] for g, v in zip(grid, vals, strict=True)]
    return out


def sibling_index(markets: list[MarketData], th: Thresholds) -> dict[tuple[str, int], dict[int, tuple[float, float]]]:
    """Placeholder for cross-window research: (asset, close) → per-market (p, mid) at last snapshot."""
    out: dict[tuple[str, int], dict[int, tuple[float, float]]] = defaultdict(dict)
    for md in markets:
        if not md.snapshots:
            continue
        snap = md.snapshots[len(md.snapshots) // 2]
        sigma = sigma_from_hist(md.a_hist, snap.t, md.fidelity)
        book = _book_for(snap)
        if sigma is None or book.mid is None:
            continue
        a_series = {s: v for s, v in md.a_hist.items() if snap.t - 180 <= s <= snap.t}
        a_series[snap.t] = snap.a_value
        fv = fair_value(FairValueInputs(now_s=snap.t + 0.5, open_s=md.open_s, close_s=md.close_s, decimals=md.decimals,
                                        price_to_beat=md.ptb, a_series=a_series, raw_now=None, raw_past={},
                                        sigma=sigma, est_error=sigma * 3))
        out[(md.asset, md.close_s)][hash(md.slug)] = (fv.p_up, float(book.mid))
    return out


def run(markets: list[MarketData], th: Thresholds, specs: list[StrategySpec] | None = None,
        calibration: dict[str, Any] | None = None) -> dict[str, Any]:
    """Full research pass: calibration on development data, walk-forward, untouched holdout."""
    specs = specs or CRACKERBOT_SPECS
    folds, hold = purged_walk_forward(markets)
    dev = [m for f in folds for m in f]
    preds: list[tuple[float, int, str]] = []
    sib = sibling_index(markets, th)
    for md in dev:
        simulate_market(md, th, Calibrator.identity(), [], sib, preds)   # predictions only
    knots = calibration or fit_isotonic(preds)
    cal = Calibrator.from_points(knots) if knots else Calibrator.identity()
    fold_trades = [[t for md in f for t in simulate_market(md, th, cal, specs, sib)] for f in folds]
    hold_preds: list[tuple[float, int, str]] = []
    hold_trades = [t for md in hold for t in simulate_market(md, th, cal, specs, sib, hold_preds)]
    return {"folds": fold_trades, "holdout": hold_trades, "calibration": knots,
            "dev_predictions": preds, "holdout_predictions": hold_preds,
            "n_markets": len(markets), "n_dev": len(dev), "n_holdout": len(hold),
            "span": [datetime.fromtimestamp(min(m.open_s for m in markets)).isoformat() if markets else None,
                     datetime.fromtimestamp(max(m.close_s for m in markets)).isoformat() if markets else None]}

