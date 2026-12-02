"""SquawkBot simulator (D66, D70): an event-driven replay of recorded books and trades.

For every trusted settled market (degraded recordings excluded, data from 2026-11-09 on) it rebuilds what
the Engine would have seen on its 250 ms tick — the latest recorded book, replayed through the same spoof
filter, the same risk filters and halts, CrackerBot's logged call as of that moment — and drives the same
`ticklock.squawk.SquawkMarket` the Engine drives. Nothing after time t is used to decide at t.

Fills (D70):
* IOC entries: decided on the book at t, filled on the aged book at t + latency (300 ms) + the entry jitter
  (50–400 ms, seeded), after the same re-check the Engine makes; partial fills, the 2-tick cap, ≤ 20% of
  the rested depth. IOC exits: the aged book at t + latency.
* Taker fee Θ·C·p·(1−p) per fill, banker's-rounded, capped by the rounded total. Three bases are kept per
  trade: the market's own `fee_coefficient`, Θ 0.095 (D35) and the higher of the two ("conservative").
* Resting orders (dip buys, floor sells) fill only when the price trades ≥ 1¢ through the limit, at the
  limit, maker fee 0 (queue haircut).
* Settlement from markets.outcome (ties settle Up). Each trade also carries the counterfactual P&L of
  holding the whole position to resolution.
Not simulated (listed in every report): caps that span markets (open positions, exposure, loss breakers)
and the global order-rate limit — each market is replayed on its own.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import itertools
import json
import logging
import math
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import numpy as np

from ticklock import hard_rules
from ticklock.config_schema import RuntimeSettings, SquawkProfile, SquawkStop, Thresholds
from ticklock.execution.patient import fast_move
from ticklock.model.vol import IndexVol
from ticklock.research import stats as rstats
from ticklock.research.pnl import breakdown, equity_curve, honest_pnl
from ticklock.risk.engine import (
    OrderRateLimiter,
    SpoofFilter,
    SystemHealth,
    halt_reasons,
    macro_active,
    market_risk_reasons,
)
from ticklock.squawk import (
    ZERO,
    Action,
    CancelEntry,
    CancelSell,
    Enter,
    ExitMachine,
    Fill,
    Obs,
    Position,
    Record,
    RestSell,
    SellIOC,
    SquawkMarket,
    decision,
    exact_fee,
    fill_buy,
    fill_sell,
    observe,
    size_entry,
)
from ticklock.venue.models import Book, Level

log = logging.getLogger("ticklock.research.squawk")

SIM_VERSION = "1"
DATA_START = datetime(2026, 11, 9, tzinfo=UTC)      # clean recordings only (D26/D27; prompt)
TICK_MS = 250                                       # the Engine's tick
WARMUP_S = 120                                      # books fed to the spoof filter before the first decision
LATENCY_MS = 300
THETA_095 = Decimal("0.095")
HOLDOUT_FRAC = 0.30
SPLIT_GAP_S = 3600
WINDOW_S = {"5m": 300, "15m": 900, "1h": 3600}
PROFILE_KEY = {"5m": "m5", "15m": "m15", "1h": "h1"}
STRATEGIES = ("squawk_cross", "squawk_dip")
NOT_SIMULATED = ["caps across markets (open positions, exposure, loss breakers) and the global order-rate limit: "
                 "each market is replayed on its own",
                 "chop is counted from the 1 s index crossing the price to beat (the Engine uses its model's z)",
                 "books are recorded at most every 250 ms: a quote that flickered faster can look rested here"]
_HEALTH = SystemHealth()


# ================================================================== data
@dataclass
class AssetSeries:
    """1 s index per asset with the Engine's volatility state replayed second by second."""
    lo: int
    value: np.ndarray
    spike: np.ndarray
    sigma: np.ndarray

    @classmethod
    def build(cls, lo: int, points: dict[int, float], hi: int) -> AssetSeries:
        n = max(0, hi - lo)
        value = np.full(n, np.nan, dtype=np.float64)          # prices need the precision
        spike, sigma = np.full(n, np.nan, dtype=np.float32), np.full(n, np.nan, dtype=np.float32)
        vol = IndexVol.default()
        for s in range(lo, hi):
            v = points.get(s)
            if v is not None:
                vol.update(s, v)
                value[s - lo] = v
            r = vol.spike_ratio()
            sg = vol.sigma(v) if vol.ready else None
            if r is not None:
                spike[s - lo] = r
            if sg is not None:
                sigma[s - lo] = sg
        return cls(lo, value, spike, sigma)

    def at(self, arr: np.ndarray, s: int) -> float | None:
        i = s - self.lo
        if 0 <= i < arr.shape[0] and math.isfinite(arr[i]):
            return float(arr[i])
        return None


@dataclass
class Tape:
    """Everything recorded about one settled market that a decision may use (as of its time)."""
    slug: str
    asset: str
    horizon: str
    t_open: int
    t_close: int
    ptb: float
    outcome: str
    theta: Decimal
    books: list[tuple[int, Book]] = field(default_factory=list)            # (local ms, book), ascending
    trade_ms: list[int] = field(default_factory=list)
    calls: list[tuple[int, str, str | None]] = field(default_factory=list)  # (ms, call state, side)
    series: AssetSeries | None = None
    min_qty: Decimal = Decimal("0.01")


def _call_at(calls: list[tuple[int, str, str | None]], keys: list[int], at: int) -> tuple[str | None, str | None]:
    i = bisect.bisect_right(keys, at) - 1
    return (calls[i][1], calls[i][2]) if i >= 0 else (None, None)


def observations(tape: Tape, th: Thresholds, macro: list[Any], seconds_left_from: float,
                 tick_ms: int = TICK_MS) -> list[Obs]:
    """The Engine's view of the market on its 250 ms tick from `seconds_left_from` before the close (and never
    before the open) to the close: aged quote, halts, risk filters, CrackerBot's call, fast-move flag."""
    close_ms, open_ms = tape.t_close * 1000, tape.t_open * 1000
    start = max(open_ms, close_ms - int(seconds_left_from * 1000) - 1000)
    sf = SpoofFilter()
    books, bi, cur = tape.books, 0, None
    while bi < len(books) and books[bi][0] < start - WARMUP_S * 1000:
        bi += 1
    call_keys = [c[0] for c in tape.calls]
    sr = tape.series
    crossings: list[int] = []
    if sr is not None:              # chop: the index crossing the price to beat (seconds, ascending)
        last = 0
        for s in range(tape.t_open - 300, tape.t_close):
            v = sr.at(sr.value, s)
            if v is None:
                continue
            sign = 1 if v >= tape.ptb else -1
            if last and sign != last:
                crossings.append(s)
            last = sign
    out: list[Obs] = []
    t = start
    while t < close_ms:
        while bi < len(books) and books[bi][0] <= t:
            ts, b = books[bi]
            sf.observe(b, ts)
            cur = b
            bi += 1
        if cur is None:
            t += tick_ms
            continue
        sec = t // 1000 - 1                          # newest index second published by t (no look-ahead)
        book = cur
        halts = halt_reasons(feeds=[], health=_HEALTH, at_ms=t, rule_ok=True, book=book)
        risk = market_risk_reasons(
            th=th, book=book, stable_depth=lambda: sf.stable_depth(book, t),   # noqa: B023 - called right here
            spike=sr.at(sr.spike, sec) if sr else None,
            crossings_5m=bisect.bisect_right(crossings, sec) - bisect.bisect_right(crossings, sec - 300),
            trades_10s=bisect.bisect_right(tape.trade_ms, t) - bisect.bisect_right(tape.trade_ms, t - 10_000),
            macro=macro_active(macro, t))
        fast = False
        if sr is not None:
            series = {s: v for s in range(sec - 6, sec + 1) if (v := sr.at(sr.value, s)) is not None}
            fast = fast_move(series, sec, sr.at(sr.sigma, sec))
        call, side = _call_at(tape.calls, call_keys, t)
        out.append(observe(t, (close_ms - t) / 1000, sf.aged(book, t), halts, risk, call, side, fast))
        t += tick_ms
    return out


# ================================================================== one strategy on one market
class ExitDriver:
    """Simulated fills for one position's exits: IOC sells land on the book `latency_ms` later; a resting
    floor sell is live from `latency_ms` after it is placed and fills 1¢ through (paper rule)."""

    def __init__(self, theta: Decimal, latency_ms: int) -> None:
        self.theta, self.latency_ms = theta, latency_ms
        self.due: tuple[int, SellIOC] | None = None
        self.floor_live_ms: int | None = None
        self.exits: list[tuple[Fill, str]] = []
        self.floor_qty = ZERO
        self.closed_ms: int | None = None

    def before(self, o: Obs, m: ExitMachine, ioc_done: Any, floor_done: Any) -> None:
        if self.due is not None and o.at_ms >= self.due[0]:
            a = self.due[1]
            self.due = None
            f = fill_sell(o.quote, m.side, a.qty, a.limit, self.theta)
            self.exits.append((f, a.kind))
            self.after(ioc_done(f, a.kind, o), o)
        if self.floor_live_ms is not None and o.at_ms >= self.floor_live_ms and m.rest_fills(o):
            q = m.rest_qty
            self.floor_qty += q
            floor_done(q)
        if m.phase == "CLOSED" and self.closed_ms is None:
            self.closed_ms = o.at_ms

    def after(self, acts: list[Action], o: Obs) -> None:
        for a in acts:
            if isinstance(a, SellIOC):
                self.due = (o.at_ms + self.latency_ms, a)
            elif isinstance(a, RestSell):
                self.floor_live_ms = o.at_ms + self.latency_ms
            elif isinstance(a, CancelSell):
                self.floor_live_ms = None


@dataclass
class Filled:
    """A position the simulator opened, with everything needed to price it under each fee basis."""
    pos: Position
    entry: Fill
    maker: bool
    at_ms: int
    obs_index: int
    driver: ExitDriver


def simulate(tape: Tape, obs: list[Obs], strategy: str, profile: SquawkProfile, settings: RuntimeSettings, *,
             latency_ms: int = LATENCY_MS, seed: int = 0, equity: Decimal = Decimal("1000"),
             track_exits: bool = True, log: list[tuple[int, str, str, str]] | None = None
             ) -> tuple[list[Filled], list[tuple[Record, int]], SquawkMarket]:
    """Drive one SquawkMarket over the observations with simulated fills. Returns the positions it opened,
    the records (blocked triggers, unfilled dips) with their time, and the final market state."""
    rng = random.Random(f"{seed}:{tape.slug}:{strategy}")
    m = SquawkMarket(strategy, profile)
    rate = OrderRateLimiter()
    theta = tape.theta
    due_buy: tuple[int, Enter, Decimal] | None = None
    rest_buy: tuple[int, Decimal] | None = None          # (live from ms, contracts)
    opened: list[Filled] = []
    records: list[tuple[Record, int]] = []
    cur: Filled | None = None

    def ioc_done(f: Fill, kind: str, o: Obs) -> list[Action]:
        return m.exit_ioc_done(f.qty, f.avg, f.fee, kind, o)

    for k, o in enumerate(obs):
        if due_buy is not None and o.at_ms >= due_buy[0]:
            _, e, qty = due_buy
            due_buy = None
            if not m.recheck(o):
                m.entry_done(ZERO, None, ZERO, o)
            else:
                f = fill_buy(o.quote, e.side, qty, e.limit, theta)
                pos = m.entry_done(f.qty, f.avg, f.fee, o)
                if pos is not None:
                    cur = Filled(pos, f, False, o.at_ms, k, ExitDriver(theta, latency_ms))
                    opened.append(cur)
        if rest_buy is not None and m.pending is not None and o.at_ms >= rest_buy[0] and m.resting_buy_fills(o):
            e, qty = m.pending, rest_buy[1]
            rest_buy = None
            f = Fill(((e.limit, qty),), qty, e.limit, ZERO)                       # maker: no fee
            pos = m.entry_done(qty, e.limit, ZERO, o)
            if pos is not None:
                cur = Filled(pos, f, True, o.at_ms, k, ExitDriver(theta, latency_ms))
                opened.append(cur)
        if track_exits and cur is not None and m.position is cur.pos:
            cur.driver.before(o, cur.pos.exit, ioc_done, m.floor_filled)
        free = rate.check(tape.slug, o.at_ms) is None
        acts = m.step(o, can_open=free, can_sell=free)
        if log is not None:
            log += [decision(o.at_ms, a, m) for a in acts]
        for a in acts:
            if isinstance(a, Enter):
                sz = size_entry(settings.squawk, a.limit if a.order == "rest" else a.price, theta, equity,
                                o.quote.buy_levels(a.side), a.limit, tape.min_qty, resting=a.order == "rest")
                if sz is None:
                    m.entry_done(ZERO, None, ZERO, o)
                    continue
                rate.record(tape.slug, o.at_ms)
                jitter = int(rng.uniform(*hard_rules.ENTRY_JITTER_MS))
                if a.order == "take":
                    due_buy = (o.at_ms + latency_ms + jitter, a, sz[0])
                else:
                    rest_buy = (o.at_ms + latency_ms + jitter, sz[0])
            elif isinstance(a, CancelEntry):
                rest_buy = None
            elif isinstance(a, SellIOC | RestSell):
                rate.record(tape.slug, o.at_ms)
                if cur is not None:
                    cur.driver.after([a], o)
            elif isinstance(a, CancelSell):
                if cur is not None:
                    cur.driver.after([a], o)
            elif isinstance(a, Record):
                records.append((a, o.at_ms))
        if cur is not None and cur.pos.exit.phase == "CLOSED" and cur.driver.closed_ms is None:
            cur.driver.closed_ms = o.at_ms
    if obs:
        for a in m.settle(tape.outcome, obs[-1]):
            if isinstance(a, Record):
                records.append((a, obs[-1].at_ms))
    return opened, records, m


def replay_exit(f: Filled, obs: list[Obs], stop: SquawkStop, theta: Decimal, latency_ms: int) -> Filled:
    """The same position under a different exit setting: a fresh ExitMachine driven from the fill onwards
    exactly as `simulate` drives it (used by the sweep; tests prove it matches a full run)."""
    p = f.pos
    x = ExitMachine(p.side, p.avg, p.qty, stop)
    pos = Position(p.side, p.qty, p.avg, p.fee, p.cost, p.opened_ms, p.seconds_left, p.price_seen, x)
    d = ExitDriver(theta, latency_ms)

    def ioc_done(fl: Fill, kind: str, o: Obs) -> list[Action]:
        return x.ioc_done(fl.qty, fl.avg, fl.fee, kind, o)

    for o in obs[f.obs_index:]:
        d.before(o, x, ioc_done, x.rest_done)
        d.after(x.step(o), o)
        if x.phase == "CLOSED" and d.closed_ms is None:
            d.closed_ms = o.at_ms
    return Filled(pos, f.entry, f.maker, f.at_ms, f.obs_index, d)


# ================================================================== pricing a trade
def _pnl(f: Filled, outcome: str, theta: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """(net P&L, fees, held-to-resolution P&L) under fee coefficient `theta`."""
    p = f.pos
    entry_fee = ZERO if f.maker else f.entry.fee_at(theta)
    cost = (p.avg * p.qty) + entry_fee
    proceeds, fees = ZERO, entry_fee
    for fl, _ in f.driver.exits:
        if fl.qty > 0 and fl.avg is not None:
            fee = fl.fee_at(theta)
            proceeds += fl.avg * fl.qty - fee
            fees += fee
    proceeds += f.driver.floor_qty * p.exit.floor
    held = p.exit.held
    settle = held if outcome == p.side else ZERO
    held_pnl = (p.qty if outcome == p.side else ZERO) - cost
    return proceeds + settle - cost, fees, held_pnl


def trade_row(tape: Tape, strategy: str, f: Filled, split: str) -> dict[str, Any]:
    p = f.pos
    worst = max(tape.theta, THETA_095)
    by = {name: _pnl(f, tape.outcome, th) for name, th in (("market", tape.theta), ("t095", THETA_095),
                                                           ("worst", worst))}
    sold = [(fl.avg, fl.qty) for fl, _ in f.driver.exits if fl.qty > 0 and fl.avg is not None]
    if f.driver.floor_qty > 0:
        sold.append((p.exit.floor, f.driver.floor_qty))
    sq = sum((q for _, q in sold), ZERO)
    exit_price = (sum((a * q for a, q in sold), ZERO) / sq) if sq > 0 else None
    return {
        "strategy": strategy, "mode": "threshold" if strategy == "squawk_cross" else "dip", "slug": tape.slug,
        "coin": tape.asset, "window": tape.horizon, "side": p.side, "split": split,
        "at_s": f.at_ms / 1000, "closed_s": (f.driver.closed_ms or tape.t_close * 1000) / 1000,
        "seconds_left": round(p.seconds_left, 1), "price": float(p.avg), "price_seen": float(p.price_seen),
        "qty": float(p.qty), "slippage": float((p.avg - p.price_seen) * p.qty), "maker_entry": f.maker,
        "exit_type": p.exit.exit_type(tape.outcome), "exit_price": float(exit_price) if exit_price is not None else None,
        "trigger": float(p.exit.trigger), "floor": float(p.exit.floor), "outcome": tape.outcome,
        "theta": float(tape.theta),
        **{("pnl" if k == "market" else f"pnl_{k}"): float(v[0]) for k, v in by.items()},
        **{("fee" if k == "market" else f"fee_{k}"): float(v[1]) for k, v in by.items()},
        **{("held_pnl" if k == "market" else f"held_pnl_{k}"): float(v[2]) for k, v in by.items()},
    }


def record_row(tape: Tape, strategy: str, r: Record, at_ms: int, split: str) -> dict[str, Any]:
    win = r.side == tape.outcome
    price = r.price
    theta = max(tape.theta, THETA_095)
    ev = (float((Decimal(1) if win else ZERO) - price - exact_fee(Decimal(1), price, theta))
          if price is not None else None)
    return {"strategy": strategy, "kind": r.kind, "slug": tape.slug, "coin": tape.asset, "window": tape.horizon,
            "side": r.side, "price": float(price) if price is not None else None, "seconds_left": round(r.seconds_left, 1),
            "reason": r.reason, "at_s": at_ms / 1000, "outcome": tape.outcome, "win": win, "ev_contract": ev,
            "split": split}


def basis(rows: list[dict[str, Any]], which: str) -> list[dict[str, Any]]:
    """Rows priced under one fee basis: market (each market's Θ), t095 (Θ 0.095) or worst (the higher)."""
    if which == "market":
        return rows
    return [{**r, "pnl": r[f"pnl_{which}"], "fee": r[f"fee_{which}"], "held_pnl": r[f"held_pnl_{which}"],
             "theta": max(r["theta"], 0.095) if which == "worst" else 0.095} for r in rows]


# ================================================================== loading (read-only)
async def list_tapes(conn: Any, since_s: int, until_s: int, horizons: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from ticklock.research.edge import loader
    allm = [m for m in await loader.list_markets(conn, since_s, until_s) if m["horizon"] in horizons]
    ok = await loader.trusted(conn, allm)
    notes = {"listed": len(allm), "trusted": len(ok), "excluded_degraded": len(allm) - len(ok)}
    return [m for m in allm if m["slug"] in ok], notes


async def load_series(conn: Any, asset: str, lo: int, hi: int) -> AssetSeries:
    from sqlalchemy import text
    rows = (await conn.execute(text(
        "SELECT extract(epoch FROM ts)::bigint, value::float8 FROM index_ticks WHERE asset = :a AND ts >= :lo "
        "AND ts < :hi"), {"a": asset, "lo": datetime.fromtimestamp(lo, UTC), "hi": datetime.fromtimestamp(hi, UTC)})).all()
    return AssetSeries.build(lo, {int(s): float(v) for s, v in rows}, hi)


def _levels(raw: str | None, reverse: bool) -> list[Level]:
    import orjson
    lv = orjson.loads(raw) if raw else []
    out = [Level(Decimal(str(p)), Decimal(str(q))) for p, q in lv]
    out.sort(key=lambda x: x.price, reverse=reverse)
    return out


async def load_tape(conn: Any, mk: dict[str, Any], seconds_left_from: float, series: AssetSeries | None) -> Tape:
    from sqlalchemy import text
    start = max(mk["t_open"], mk["t_close"] - int(seconds_left_from) - 1) - WARMUP_S
    lo, hi = datetime.fromtimestamp(start, UTC), datetime.fromtimestamp(mk["t_close"], UTC)
    tape = Tape(mk["slug"], mk["asset"], mk["horizon"], mk["t_open"], mk["t_close"], float(mk["o"]), mk["outcome"],
                Decimal(str(mk["theta"])) if mk["theta"] else THETA_095, series=series)
    for ts, bids, asks, state in (await conn.execute(text(
            "SELECT (extract(epoch FROM ts) * 1000)::bigint, bids::text, asks::text, state FROM book_snapshots "
            "WHERE slug = :s AND ts >= :lo AND ts <= :hi ORDER BY ts"), {"s": mk["slug"], "lo": lo, "hi": hi})).all():
        tape.books.append((int(ts), Book(mk["slug"], _levels(bids, True), _levels(asks, False), state or "", None,
                                         int(ts))))
    tape.trade_ms = [int(r[0]) for r in (await conn.execute(text(
        "SELECT (extract(epoch FROM ts) * 1000)::bigint FROM venue_trades WHERE slug = :s AND ts >= :lo AND ts <= :hi "
        "ORDER BY ts"), {"s": mk["slug"], "lo": lo, "hi": hi})).all()]
    tape.calls = [(int(ts), str(call or state), side) for ts, state, call, side in (await conn.execute(text(
        "SELECT (extract(epoch FROM ts) * 1000)::bigint, state, inputs->>'call', side FROM signal_events "
        "WHERE slug = :s AND ts <= :hi ORDER BY ts"), {"s": mk["slug"], "hi": hi})).all()]
    return tape


# ================================================================== runs
async def load_settings(conn: Any) -> RuntimeSettings:
    """The newest saved settings, read on the read-only session (never creates a version)."""
    from sqlalchemy import text

    from ticklock.config_schema import parse_settings
    row = (await conn.execute(text("SELECT data FROM settings_versions ORDER BY version DESC LIMIT 1"))).scalar()
    return parse_settings(row)


def split_of(markets: list[dict[str, Any]], holdout_frac: float = HOLDOUT_FRAC) -> tuple[dict[str, str], dict[str, Any]]:
    """Oldest 70% in-sample, newest 30% holdout by window end, with a one-hour gap so no market's window
    touches both (D34)."""
    ms = sorted(markets, key=lambda m: (m["t_close"], m["slug"]))
    cut = int(len(ms) * (1 - holdout_frac))
    out: dict[str, str] = {}
    cut_close = ms[cut - 1]["t_close"] if 0 < cut <= len(ms) else None
    for i, m in enumerate(ms):
        if i < cut:
            out[m["slug"]] = "in_sample"
        elif cut_close is None or m["t_open"] >= cut_close + SPLIT_GAP_S:
            out[m["slug"]] = "holdout"
    info = {"in_sample": sum(1 for v in out.values() if v == "in_sample"),
            "holdout": sum(1 for v in out.values() if v == "holdout"),
            "gap_dropped": len(ms) - len(out),
            "holdout_from": datetime.fromtimestamp(cut_close + SPLIT_GAP_S, UTC).isoformat() if cut_close else None}
    return out, info


def reach(profile: SquawkProfile, horizon: str) -> float:
    """How long before the close a strategy can act in this window (so observations start there)."""
    w = WINDOW_S[horizon]
    return float(min(w, max(profile.entry_max_seconds_left if profile.cross_enabled else 0,
                            max(profile.touch_max_seconds_left, profile.buy_max_seconds_left)
                            if profile.dip_enabled else 0)))


def enabled_strategies(profile: SquawkProfile) -> list[str]:
    return [s for s, on in (("squawk_cross", profile.cross_enabled), ("squawk_dip", profile.dip_enabled)) if on]


@dataclass
class Grid:
    """Research sweep (D45): entry_min_price, entry_max_seconds_left, stop trigger, X, dip_price, touch window."""
    entry_min: tuple[str, ...] = ("0.75", "0.80", "0.85", "0.90")
    entry_frac: tuple[float, ...] = (1 / 6, 1 / 3, 1 / 2)           # entry_max_seconds_left as window fractions
    dip_price: tuple[str, ...] = ("0.60", "0.65", "0.70", "0.75")
    touch_frac: tuple[float, ...] = (1 / 3, 2 / 3, 1.0)
    stops: tuple[tuple[str, str] | None, ...] = (None, ("0.10", "0.15"), ("0.15", "0.20"), ("0.15", "0.30"),
                                                 ("0.20", "0.25"))     # (stop_offset, X) or None = no stop

    def entries(self, base: SquawkProfile, horizon: str, mode: str) -> list[tuple[str, SquawkProfile]]:
        w = WINDOW_S[horizon]
        out = []
        if mode == "cross":
            for lo, fr in itertools.product(self.entry_min, self.entry_frac):
                secs = max(int(w * fr), base.min_seconds_left)
                hi = min(Decimal(lo) + Decimal("0.10"), Decimal("0.97"))
                out.append((f"min={lo} left≤{secs}s", base.model_copy(update={
                    "entry_min_price": Decimal(lo), "entry_max_price": hi, "entry_max_seconds_left": secs})))
        else:
            for dp, fr in itertools.product(self.dip_price, self.touch_frac):
                secs = max(int(w * fr), base.min_seconds_left)
                d = Decimal(dp)
                out.append((f"dip={dp} touch≤{secs}s", base.model_copy(update={
                    "dip_price": d, "dip_disarm_price": d - Decimal("0.10"), "touch_price": max(base.touch_price, d),
                    "touch_max_seconds_left": secs})))
        return out

    def exits(self, base: SquawkStop) -> list[tuple[str, SquawkStop]]:
        out = []
        for s in self.stops:
            if s is None:
                out.append(("no stop", base.model_copy(update={"stop_enabled": False, "take_profit_enabled": False})))
            else:
                out.append((f"stop −{s[0]} X={s[1]}", base.model_copy(update={
                    "stop_enabled": True, "stop_basis": "offset", "stop_offset": Decimal(s[0]),
                    "max_loss_per_share": Decimal(s[1]), "take_profit_enabled": False})))
        return out


async def run(settings: RuntimeSettings, *, days: int = 30, date_from: datetime | None = None,
              date_to: datetime | None = None, horizons: list[str] | None = None, latency_ms: int = LATENCY_MS,
              seed: int = 0, sweep: bool = False, grid: Grid | None = None, conservative: bool = True,
              database_url: str | None = None, limit: int | None = None, progress: Any = None) -> dict[str, Any]:
    """Backtest SquawkBot with `settings` over trusted recorded markets; optionally sweep a grid. Read-only."""
    from ticklock.research.edge import loader
    t0 = time.monotonic()
    eng = loader.read_only_engine(database_url)
    sq = settings.squawk
    windows = [h for h in (horizons or ["5m", "15m", "1h"]) if (p := sq.profile(h)) is not None and p.enabled]
    now = int(time.time())
    try:
        async with eng.connect() as conn:
            clean = await loader.first_clean_second(conn) or 0
            since = max(int(DATA_START.timestamp()), clean, now - days * 86400,
                        int(date_from.timestamp()) if date_from else 0)
            until = min(now, int(date_to.timestamp()) if date_to else now)
            markets, notes = await list_tapes(conn, since, until, windows)
            if limit:
                markets = markets[-limit:]
            splits, split_info = split_of(markets)
            assets = sorted({m["asset"] for m in markets})
            series: dict[str, AssetSeries] = {}
            if markets:
                lo = min(m["t_open"] for m in markets) - 2 * 3600
                hi = max(m["t_close"] for m in markets) + 1
                for a in assets:
                    series[a] = await load_series(conn, a, lo, hi)
            result = await _run_markets(conn, markets, splits, settings, series, latency_ms=latency_ms, seed=seed,
                                        sweep=sweep, grid=grid or Grid(), progress=progress)
    finally:
        await eng.dispose()
    report = build_report(result, settings, conservative=conservative)
    report["slugs"] = sorted({t["slug"] for t in result["trades"]} | {mk["slug"] for mk in markets})
    report.update({
        "label": "BACKTEST", "sim_version": SIM_VERSION, "config_hash": settings.config_hash(),
        "data_source": "recorded book_snapshots + venue_trades (trusted markets only, read-only session)",
        "range": [datetime.fromtimestamp(since, UTC).isoformat(), datetime.fromtimestamp(until, UTC).isoformat()],
        "windows": windows, "markets": notes, "split": split_info, "latency_ms": latency_ms, "seed": seed,
        "elapsed_s": round(time.monotonic() - t0, 1), "not_simulated": NOT_SIMULATED,
    })
    return report


async def _run_markets(conn: Any, markets: list[dict[str, Any]], splits: dict[str, str], settings: RuntimeSettings,
                       series: dict[str, AssetSeries], *, latency_ms: int, seed: int, sweep: bool, grid: Grid,
                       progress: Any) -> dict[str, Any]:
    sq = settings.squawk
    trades: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    sweep_rows: dict[str, list[dict[str, Any]]] = {}
    for n, mk in enumerate(markets):
        split = splits.get(mk["slug"])
        if split is None:
            continue
        prof = sq.profile(mk["horizon"])
        assert prof is not None
        entry_variants: dict[str, list[tuple[str, SquawkProfile]]] = {}
        far = reach(prof, mk["horizon"])
        if sweep:
            for mode in ("cross", "dip"):
                entry_variants[mode] = grid.entries(prof, mk["horizon"], mode)
                for _, p in entry_variants[mode]:
                    far = max(far, reach(p, mk["horizon"]))
        tape = await load_tape(conn, mk, far, series.get(mk["asset"]))
        obs = observations(tape, settings.thresholds, settings.macro_events, far)
        if not obs:
            continue
        for strategy in enabled_strategies(prof):
            opened, recs, _ = simulate(tape, obs, strategy, prof, settings, latency_ms=latency_ms, seed=seed)
            trades += [trade_row(tape, strategy, f, split) for f in opened]
            records += [record_row(tape, strategy, r, at, split) for r, at in recs]
        if sweep and split == "in_sample":
            for mode, variants in entry_variants.items():
                strategy = "squawk_cross" if mode == "cross" else "squawk_dip"
                base_stop = prof.cross_stop if mode == "cross" else prof.dip_stop
                exits = grid.exits(base_stop)
                for ename, p in variants:
                    entry_only = p.model_copy(update={"cross_stop": exits[0][1], "dip_stop": exits[0][1],
                                                      "max_entries_per_market": 1, "reenter_after_stop": False})
                    opened, _, _ = simulate(tape, obs, strategy, entry_only, settings, latency_ms=latency_ms,
                                            seed=seed, track_exits=False)
                    for xname, stop in exits:
                        rows = sweep_rows.setdefault(f"{strategy} | {ename} | {xname}", [])
                        for f in opened:
                            rows.append(trade_row(tape, strategy, replay_exit(f, obs, stop, tape.theta, latency_ms),
                                                  split))
        if progress is not None and n % 200 == 0:
            progress(n, len(markets))
    return {"trades": trades, "records": records, "sweep": sweep_rows}


# ================================================================== the report (rule 8)
def _side(rows: list[dict[str, Any]], conservative: bool) -> dict[str, Any]:
    head = "worst" if conservative else "market"
    return {"headline_basis": head, "headline": honest_pnl(basis(rows, head)),
            "by_fee": {"market": honest_pnl(rows), "t095": honest_pnl(basis(rows, "t095"))}}


def _graded(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    w = sum(1 for r in rows if r["win"])
    evs = [r["ev_contract"] for r in rows if r["ev_contract"] is not None]
    by: dict[str, int] = {}
    for r in rows:
        key = r["reason"].split(":")[0].split("(")[0].strip()
        by[key] = by.get(key, 0) + 1
    return {"n": n, "won": w, "win_rate": w / n if n else None, "win_ci": list(rstats.wilson(w, n)) if n else None,
            "ev_contract": sum(evs) / len(evs) if evs else None, "avg_price": (
                sum(r["price"] for r in rows if r["price"] is not None) / max(1, sum(1 for r in rows if r["price"] is not None))
                if rows else None), "reasons": dict(sorted(by.items(), key=lambda kv: -kv[1])[:8])}


def build_report(result: dict[str, Any], settings: RuntimeSettings, conservative: bool = True) -> dict[str, Any]:
    trades, records = result["trades"], result["records"]
    head = "worst" if conservative else "market"
    out: dict[str, Any] = {"strategies": {}, "fee_note": (
        "Headline fees: the higher of each market's own Θ and 0.095 (conservative)" if conservative
        else "Headline fees: each market's own Θ"),
        "combined": {}}
    for split in ("in_sample", "holdout"):
        rows = [t for t in trades if t["split"] == split]
        out["combined"][split] = _side(rows, conservative)
    for s in STRATEGIES:
        st: dict[str, Any] = {}
        for split in ("in_sample", "holdout"):
            rows = [t for t in trades if t["strategy"] == s and t["split"] == split]
            st[split] = _side(rows, conservative)
            recs = [r for r in records if r["strategy"] == s and r["split"] == split]
            st[split]["blocked"] = _graded([r for r in recs if r["kind"] == "blocked"])
            st[split]["armed_unfilled"] = _graded([r for r in recs if r["kind"] == "armed_unfilled"])
        st["all"] = _side([t for t in trades if t["strategy"] == s], conservative)   # for side-by-sides only
        hold = basis([t for t in trades if t["strategy"] == s and t["split"] == "holdout"], head)
        st["equity_holdout"] = equity_curve(hold)
        st["breakdown_holdout"] = breakdown(hold, ("mode", "window", "coin"))
        out["strategies"][s] = st
    out["equity_holdout"] = equity_curve(basis([t for t in trades if t["split"] == "holdout"], head))
    out["breakdown_holdout"] = breakdown(basis([t for t in trades if t["split"] == "holdout"], head),
                                         ("mode", "window", "coin"))
    out["trades_holdout"] = sorted((basis([t for t in trades if t["split"] == "holdout"], head)),
                                   key=lambda r: r["at_s"])[-400:]
    if result.get("sweep"):
        out["sweep"] = sweep_report(result["sweep"], head)
    return out


def sweep_report(rows_by: dict[str, list[dict[str, Any]]], head: str, min_trades: int = 30) -> dict[str, Any]:
    """Every grid row on the in-sample slice only (never the holdout: no tuning on it), BH-FDR across the grid,
    deflated Sharpe for the pick. Holdout figures for the pick are produced by a separate run of that config."""
    table = []
    for key, rows in rows_by.items():
        h = honest_pnl(basis(rows, head))
        table.append({"config": key, "strategy": key.split(" | ")[0], **{k: h[k] for k in (
            "n", "net_pnl", "win_rate", "win_ci", "ev_trade", "ev_trade_ci", "ev_contract", "p_value", "sharpe",
            "break_even", "stops")}})
    fdr = rstats.benjamini_hochberg({r["config"]: float(r["p_value"]) for r in table}, q=0.10) if table else {}
    sharpes = [r["sharpe"] for r in table if r["sharpe"] is not None]
    var_sr = float(np.var(sharpes, ddof=1)) if len(sharpes) > 1 else None
    picks: dict[str, Any] = {}
    for r in table:
        r["fdr_pass"] = fdr.get(r["config"], False)
        r["deflated_sharpe_prob"] = rstats.deflated_sharpe(r["sharpe"] or 0.0, r["n"], len(table),
                                                           sr_var_across_trials=var_sr)
    for s in STRATEGIES:
        cand = [r for r in table if r["strategy"] == s and r["n"] >= min_trades and r["ev_trade_ci"]]
        best = max(cand, key=lambda r: r["ev_trade_ci"][0] if r["ev_trade_ci"][0] is not None else -1e9, default=None)
        picks[s] = best["config"] if best else None
    table.sort(key=lambda r: (r["strategy"], -(r["ev_trade_ci"][0] if r["ev_trade_ci"] and r["ev_trade_ci"][0] is not None
                                                 else -1e9)))
    return {"slice": "in_sample", "n_configs": len(table), "fdr_q": 0.10, "fdr_passing": sum(1 for r in table if r["fdr_pass"]),
            "picked": picks, "rows": table,
            "rule": f"pick = best lower 95% bound of EV per trade with ≥ {min_trades} in-sample trades; "
                    "its holdout is reported once, by re-running that config"}


def profile_for(settings: RuntimeSettings, config: str, horizon: str = "15m") -> RuntimeSettings:
    """The settings with one sweep row's config applied to `horizon` (to judge the pick once on the holdout)."""
    strategy, ename, xname = config.split(" | ")
    mode = "cross" if strategy == "squawk_cross" else "dip"
    prof = settings.squawk.profile(horizon)
    assert prof is not None
    grid = Grid()
    p = next(p for n, p in grid.entries(prof, horizon, mode) if n == ename)
    stop = next(s for n, s in grid.exits(prof.cross_stop if mode == "cross" else prof.dip_stop) if n == xname)
    p = p.model_copy(update={f"{mode}_stop": stop, "cross_enabled": mode == "cross", "dip_enabled": mode == "dip"})
    key = PROFILE_KEY[horizon]
    return settings.model_copy(update={"squawk": settings.squawk.model_copy(update={key: p})})


def text_report(r: dict[str, Any]) -> str:
    """The CLI/workflow summary: holdout first, every figure with n and its interval (rule 8)."""
    def money(v: float | None) -> str:
        return "—" if v is None else f"{'+' if v >= 0 else '−'}${abs(v):,.2f}"

    def pct(v: float | None) -> str:
        return "—" if v is None else f"{v * 100:.1f}%"

    def ci(c: list[float | None] | None, f: Any) -> str:
        return "—" if not c or c[0] is None or c[1] is None else f"{f(c[0])} … {f(c[1])}"

    lines = [f"SquawkBot BACKTEST · settings {r.get('config_hash')} · sim v{r.get('sim_version')} · "
             f"{r.get('range', ['?', '?'])[0][:16]} → {r.get('range', ['?', '?'])[1][:16]} UTC",
             f"markets: {r.get('markets')} · split: {r.get('split')} · windows {r.get('windows')}",
             r.get("fee_note", ""), ""]
    for s, st in r["strategies"].items():
        for split in ("holdout", "in_sample"):
            h = st[split]["headline"]
            lines.append(f"[{s} · {split.upper()}] n={h['n']} net {money(h['net_pnl'])} · win {pct(h['win_rate'])} "
                         f"(95% CI {ci(h['win_ci'], pct)}) · EV/trade {money(h['ev_trade'])} "
                         f"(CI {ci(h['ev_trade_ci'], money)}) · EV/$1 contract "
                         f"{'—' if h['ev_contract'] is None else f'{h['ev_contract'] * 100:+.2f}¢'} "
                         f"(CI {ci(h['ev_contract_ci'], lambda v: f'{v * 100:+.2f}¢')}) · fees {money(h['fees'])} · "
                         f"slippage {money(h['slippage'])} · max DD {money(h['max_drawdown'])} · PF "
                         f"{'—' if h['profit_factor'] is None else f'{h['profit_factor']:.2f}'} · break-even "
                         f"{pct(h['break_even'])} at avg {'—' if h['avg_price'] is None else f'{h['avg_price'] * 100:.1f}¢'}"
                         f" · stops {h['stops']['n']} net vs hold {money(h['stops']['net_vs_hold'])} "
                         f"(saved {money(h['stops']['saved'])}, cost {money(h['stops']['cost'])}) · exits {h['exit_types']}")
            for fee, fh in st[split]["by_fee"].items():
                lines.append(f"    fees at {fee}: net {money(fh['net_pnl'])}, EV/trade {money(fh['ev_trade'])}")
            b, a = st[split]["blocked"], st[split]["armed_unfilled"]
            if b["n"]:
                lines.append(f"    blocked triggers n={b['n']}: side won {pct(b['win_rate'])} (CI {ci(b['win_ci'], pct)}),"
                             f" EV/contract at the trigger {b['ev_contract'] if b['ev_contract'] is None else f'{b['ev_contract'] * 100:+.2f}¢'}; {b['reasons']}")
            if a["n"]:
                lines.append(f"    armed, never filled n={a['n']}: side won {pct(a['win_rate'])} (CI {ci(a['win_ci'], pct)}); {a['reasons']}")
    if "sweep" in r:
        sw = r["sweep"]
        lines += ["", f"SWEEP (in-sample only): {sw['n_configs']} configs, {sw['fdr_passing']} pass BH-FDR q=0.10; "
                      f"picked {sw['picked']}"]
        for row in sw["rows"][:12]:
            lines.append(f"  {row['config']}: n={row['n']} EV/trade {money(row['ev_trade'])} "
                         f"(CI {ci(row['ev_trade_ci'], money)}) DSR {row['deflated_sharpe_prob']:.2f} "
                         f"FDR {'pass' if row['fdr_pass'] else 'no'}")
    if r.get("pick_holdout"):
        lines.append("")
        for s, ph in r["pick_holdout"].items():
            h = ph["headline"]
            lines.append(f"PICK ON HOLDOUT [{s}: {ph['config']}] n={h['n']} net {money(h['net_pnl'])} EV/trade "
                         f"{money(h['ev_trade'])} (CI {ci(h['ev_trade_ci'], money)}) win {pct(h['win_rate'])} "
                         f"(CI {ci(h['win_ci'], pct)}) DSR {ph.get('deflated_sharpe_prob', 0):.2f}")
    lines += ["", "Not simulated: " + "; ".join(r.get("not_simulated", []))]
    return "\n".join(lines)


async def run_with_pick(settings: RuntimeSettings, **kw: Any) -> dict[str, Any]:
    """Default settings + sweep on the in-sample slice, then each pick judged once on the holdout."""
    rep = await run(settings, sweep=True, **kw)
    picks = rep.get("sweep", {}).get("picked", {})
    rep["pick_holdout"] = {}
    n_trials = rep.get("sweep", {}).get("n_configs", 1)
    for s, cfg in picks.items():
        if not cfg:
            continue
        alt = profile_for(settings, cfg, (kw.get("horizons") or ["15m"])[0])
        r2 = await run(alt, **{**kw, "horizons": kw.get("horizons") or ["15m"]})
        h = r2["strategies"][s]["holdout"]
        sr = h["headline"]["sharpe"] or 0.0
        rep["pick_holdout"][s] = {"config": cfg, **h,
                                  "deflated_sharpe_prob": rstats.deflated_sharpe(sr, h["headline"]["n"], n_trials)}
    return rep


# ================================================================== 1-minute backfill (entries only)
BACKFILL_LABEL = "BACKFILL — stops not simulated (1-minute venue prices, no depth; never merged with recorded results)"


def backfill_entry(md: Any, profile: SquawkProfile, strategy: str) -> dict[str, Any] | None:
    """Entry on the venue's 1-minute prices, held to resolution. Fill: the worse of this point and the next
    plus one tick (the same haircut as research/backtest.py), $5 at the market's Θ (or 0.095 if higher)."""
    from ticklock.research.backtest import STAKE, TICK
    w = WINDOW_S[md.horizon]
    armed = False
    pts = md.snapshots
    for i, s in enumerate(pts):
        left = md.close_s - s.t
        if left > w or s.t < md.open_s:
            continue
        for side in ("UP", "DOWN"):
            px = s.yes_ask if side == "UP" else ((1 - s.yes_bid) if s.yes_bid is not None else None)
            if px is None:
                continue
            if strategy == "squawk_cross":
                ok = (profile.entry_min_price <= px <= profile.entry_max_price
                      and profile.min_seconds_left <= left <= profile.entry_max_seconds_left)
            else:
                if not armed and px >= profile.touch_price and left <= profile.touch_max_seconds_left:
                    armed = side                         # type: ignore[assignment]
                    continue
                ok = (armed == side and px <= profile.dip_price and px >= profile.dip_disarm_price
                      and profile.min_seconds_left <= left <= profile.buy_max_seconds_left)
            if not ok:
                continue
            nxt = pts[i + 1] if i + 1 < len(pts) and pts[i + 1].t - s.t <= 90 else None
            later = None
            if nxt is not None:
                later = nxt.yes_ask if side == "UP" else ((1 - nxt.yes_bid) if nxt.yes_bid is not None else None)
            fill = max(px, later if later is not None else px) + TICK
            if fill >= 1:
                return None
            theta = max(Decimal(str(md.theta)), THETA_095)
            qty = (STAKE / (fill + exact_fee(Decimal(1), fill, theta))).quantize(Decimal("0.01"))
            fee = exact_fee(qty, fill, theta).quantize(Decimal("0.01"))
            cost = fill * qty + fee
            pnl = (qty if md.outcome == side else ZERO) - cost
            return {"strategy": strategy, "slug": md.slug, "coin": md.asset, "window": md.horizon, "side": side,
                    "at_s": float(s.t), "seconds_left": float(left), "price": float(fill), "qty": float(qty),
                    "fee": float(fee), "slippage": float((fill - px) * qty), "pnl": float(pnl), "theta": float(theta),
                    "exit_type": "RESOLVED_WIN" if md.outcome == side else "RESOLVED_LOSS", "outcome": md.outcome}
    return None


async def run_backfill(settings: RuntimeSettings, days: int = 60) -> dict[str, Any]:
    """Entries only, on markets without a trusted recording (the venue's 1-minute prices). Separate report."""
    from ticklock.research.dataset import load_markets
    windows = [h for h in ("5m", "15m", "1h") if (p := settings.squawk.profile(h)) is not None and p.enabled]
    mds = [md for md in await load_markets(days=days, horizons=tuple(windows)) if md.fidelity == "backfill"]
    out: dict[str, Any] = {"label": BACKFILL_LABEL, "markets": len(mds), "strategies": {}}
    for s in STRATEGIES:
        rows = []
        for md in mds:
            prof = settings.squawk.profile(md.horizon)
            if prof is None or s not in enabled_strategies(prof):
                continue
            r = backfill_entry(md, prof, s)
            if r is not None:
                rows.append(r)
        out["strategies"][s] = honest_pnl(rows)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ticklock.research.squawk_sim",
                                 description="SquawkBot backtest on recorded data (read-only).")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--windows", default="", help="comma list of 5m,15m,1h (default: the enabled profiles)")
    ap.add_argument("--sweep", action="store_true", help="also sweep the research grid on the in-sample slice")
    ap.add_argument("--market-fees", action="store_true", help="headline at each market's Θ (default: conservative)")
    ap.add_argument("--latency-ms", type=int, default=LATENCY_MS)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0, help="only the newest N markets (smoke runs)")
    ap.add_argument("--json", default="", help="write the full report here")
    ap.add_argument("--backfill", action="store_true", help="entries only on 1-minute venue prices (separate report)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    if args.backfill:
        async def bf() -> dict[str, Any]:
            from ticklock.research.edge import loader
            eng = loader.read_only_engine()
            try:
                async with eng.connect() as conn:
                    settings = await load_settings(conn)
            finally:
                await eng.dispose()
            return await run_backfill(settings, args.days)
        rep_bf = asyncio.run(bf())
        print(json.dumps(rep_bf, default=str, indent=1))
        return 0

    async def go() -> dict[str, Any]:
        return await cli_run(days=args.days, windows=args.windows, sweep=args.sweep, market_fees=args.market_fees,
                             latency_ms=args.latency_ms, seed=args.seed, limit=args.limit)
    rep = asyncio.run(go())
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(rep, fh, default=str)
    print(text_report(rep))
    n = sum(st["holdout"]["headline"]["n"] for st in rep["strategies"].values())
    print("SQUAWK_SIM_OK" if n else "SQUAWK_SIM_EMPTY")
    return 0


async def cli_run(*, days: int = 30, windows: str = "", sweep: bool = False, market_fees: bool = False,
                  latency_ms: int = LATENCY_MS, seed: int = 0, limit: int = 0, database_url: str | None = None
                  ) -> dict[str, Any]:
    """The server button's run: the live settings, read on a read-only session; optional sweep + pick."""
    from ticklock.research.edge import loader
    eng = loader.read_only_engine(database_url)
    try:
        async with eng.connect() as conn:
            settings = await load_settings(conn)
    finally:
        await eng.dispose()
    kw: dict[str, Any] = {"days": days, "latency_ms": latency_ms, "seed": seed, "conservative": not market_fees,
                              "limit": limit or None, "horizons": [w for w in windows.split(",") if w] or None,
                              "database_url": database_url,
                              "progress": lambda i, n: log.info("squawk sim: %d/%d markets", i, n)}
    return await (run_with_pick(settings, **kw) if sweep else run(settings, **kw))


if __name__ == "__main__":
    sys.exit(main())

