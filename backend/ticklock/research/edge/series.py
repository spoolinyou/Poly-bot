"""Data containers for the edge research, and the *views* a feature is allowed to read.

Leak rule: a feature never sees `AssetData` or `MarketData`. It gets a view built by
`AssetData.view(t)` / `MarketData.view(t)`, which physically cuts every array at what had
arrived by second `t`. `tests/test_edge_no_lookahead.py` rewrites everything after `t` and
requires identical features.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ticklock.research.edge.config import LOOKBACK_S

NAN = float("nan")


def _ffill(a: np.ndarray, limit: int) -> np.ndarray:
    """Causal forward fill of NaNs, at most `limit` steps."""
    return pd.Series(a).ffill(limit=limit).to_numpy()


COMP_WINDOW_S = 1800      # trailing window of each exchange's offset in the composite
COMP_FFILL_S = 5


def composite(ex_mid: np.ndarray) -> np.ndarray:
    """Median of the exchanges' mids after removing each exchange's own trailing offset, so an
    exchange dropping in or out doesn't move the composite. Every step uses data ≤ s only: the
    offset at s is the trailing 30-minute median of (exchange mid − raw median). The value at s
    therefore depends only on seconds s − 1804 … s, which lets the live store cache it."""
    n = ex_mid.shape[1] if ex_mid.ndim == 2 else 0
    if not ex_mid.size:
        return np.full(n, NAN)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        raw = np.nanmedian(ex_mid, axis=0)
        diff = pd.DataFrame((ex_mid - raw).T)
        off = diff.rolling(COMP_WINDOW_S, min_periods=30).median().to_numpy().T
        off = np.where(np.isnan(off), 0.0, off)
        comp = np.nanmedian(ex_mid - off, axis=0)
    return _ffill(comp, COMP_FFILL_S)


def median_spread(ex_spread: np.ndarray) -> np.ndarray:
    n = ex_spread.shape[1] if ex_spread.ndim == 2 else 0
    if not ex_spread.size:
        return np.full(n, NAN)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)       # seconds with no exchange at all
        return np.nanmedian(ex_spread, axis=0)


@dataclass
class AssetData:
    """One asset on a 1-second grid `t0 … t0+n−1` (epoch seconds)."""

    asset: str
    t0: int
    index: np.ndarray               # venue settlement statistic A(s) (rolling 60 s average); NaN = missing
    index_avail: np.ndarray         # epoch seconds when that tick reached us; NaN = missing
    ex_mid: np.ndarray              # (exchanges, n) spot mid sampled at second s
    ex_spread: np.ndarray           # (exchanges, n) relative spread
    buy: np.ndarray                 # taker-buy volume in the second ending at s, summed over exchanges
    sell: np.ndarray
    perp_t: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))   # 1 m candle open time
    perp_close: np.ndarray = field(default_factory=lambda: np.zeros(0))
    # The live store passes these in from its per-second cache (livedata.py); research computes them.
    given_comp: np.ndarray | None = field(default=None, repr=False)
    given_spread: np.ndarray | None = field(default=None, repr=False)
    comp: np.ndarray = field(init=False)        # causal spot composite mid
    spread: np.ndarray = field(init=False)      # median relative spread

    def __post_init__(self) -> None:
        self.comp = self.given_comp if self.given_comp is not None else composite(self.ex_mid)
        self.spread = self.given_spread if self.given_spread is not None else median_spread(self.ex_spread)

    @property
    def n(self) -> int:
        return int(self.index.shape[0])

    def view(self, t: int) -> AssetView:
        """Everything that had arrived by second `t` (at most LOOKBACK_S of it).

        Spot: the recorder stamps a sample with the second it was taken in, so the row stamped s
        can hold up to a second of data after s. It only counts once that second is over: at t the
        newest visible row is the one stamped t − 1. Index: a tick counts from its arrival time."""
        hi = min(self.n, t - self.t0)                     # spot rows stamped ≤ t − 1
        if hi <= 0:
            return AssetView(self.asset, t, np.zeros(0), np.zeros(0), np.zeros((self.ex_mid.shape[0], 0)),
                             np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0))
        lo = max(0, hi - LOOKBACK_S - 1)
        # the newest index tick that had been received by t (it may be the one stamped t)
        ih = min(self.n, hi + 1)
        while ih > lo and not (self.index_avail[ih - 1] <= t):
            ih -= 1
        idx = self.index[lo:ih].copy()
        idx[~(self.index_avail[lo:ih] <= t)] = NAN        # stamped earlier but received after t
        pk = int(np.searchsorted(self.perp_t, t - 62, side="right"))   # candles closed ≥ 2 s before t
        return AssetView(self.asset, t, idx, self.comp[lo:hi], self.ex_mid[:, lo:hi], self.spread[lo:hi],
                         self.buy[lo:hi], self.sell[lo:hi], self.perp_t[:pk], self.perp_close[:pk],
                         np.asarray([t - (self.t0 + ih - 1)], dtype=float))


@dataclass
class AssetView:
    """What had arrived by decision second `t`. Spot arrays end at the row stamped t − 1; the index
    array ends at the newest tick received by t (stamped t − index_age)."""

    asset: str
    t: int
    index: np.ndarray          # … A(last received)
    comp: np.ndarray           # … composite mid, row stamped t − 1
    ex_mid: np.ndarray
    spread: np.ndarray
    buy: np.ndarray
    sell: np.ndarray
    perp_t: np.ndarray
    perp_close: np.ndarray
    index_age: np.ndarray      # [seconds between t and the newest received index tick]

    def last(self, a: np.ndarray, back: int = 0) -> float:
        i = a.shape[0] - 1 - back
        return float(a[i]) if 0 <= i < a.shape[0] else NAN

    def tail(self, a: np.ndarray, n: int) -> np.ndarray:
        return a[-n:] if n > 0 else a[:0]


@dataclass
class MarketData:
    slug: str
    asset: str
    horizon: str
    t_open: int
    t_close: int
    price_to_beat: float
    outcome: str                        # "UP" | "DOWN"  (label — never passed to a view)
    theta: float                        # the market's own fee coefficient when it was listed
    book_ts: np.ndarray                 # local receive time, epoch seconds (float), ascending
    bid_px: np.ndarray                  # (m, 10), best first, NaN padded
    bid_qty: np.ndarray
    ask_px: np.ndarray
    ask_qty: np.ndarray
    tr_ts: np.ndarray
    tr_px: np.ndarray
    tr_qty: np.ndarray
    tr_sign: np.ndarray                 # +1 taker bought YES (Up), −1 sold, 0 unknown
    # a longer window on the same coin ending at the same instant (None if there is none)
    sib_horizon: str | None = None
    sib_price_to_beat: float | None = None
    sib_ts: np.ndarray = field(default_factory=lambda: np.zeros(0))
    sib_bid: np.ndarray = field(default_factory=lambda: np.zeros(0))
    sib_ask: np.ndarray = field(default_factory=lambda: np.zeros(0))
    # earlier windows of the same coin and length: (close time, +1 Up / −1 Down)
    prior: list[tuple[int, int]] = field(default_factory=list)
    # the BTC window with the same start and length (for ETH/SOL/XRP)
    btc_price_to_beat: float | None = None
    # best bid / ask through the window (features that look back to the open). Empty = take them from
    # the book snapshots above; the live store passes its own, longer copy (it trims full books).
    best_ts: np.ndarray = field(default_factory=lambda: np.zeros(0))
    best_bid: np.ndarray = field(default_factory=lambda: np.zeros(0))
    best_ask: np.ndarray = field(default_factory=lambda: np.zeros(0))

    @property
    def window_s(self) -> int:
        return self.t_close - self.t_open

    def view(self, t: float) -> MarketView:
        k = int(np.searchsorted(self.book_ts, t, side="right"))
        j = int(np.searchsorted(self.tr_ts, t, side="right"))
        s = int(np.searchsorted(self.sib_ts, t, side="right"))
        # an earlier window's result is public once its close value has printed (~1 s after its close)
        prior = [o for (tc, o) in self.prior if tc + 2 <= t]
        if self.best_ts.shape[0]:
            q = int(np.searchsorted(self.best_ts, t, side="right"))
            bts, bb, ba = self.best_ts[:q], self.best_bid[:q], self.best_ask[:q]
        else:
            bts, bb, ba = self.book_ts[:k], self.bid_px[:k, 0], self.ask_px[:k, 0]
        # The stamped price to beat is deliberately not passed on: a feature reads the open value
        # from the index ticks that had arrived (features.observed_open), so it cannot use a stamp
        # that did not exist yet.
        return MarketView(self.slug, self.asset, self.horizon, self.t_open, self.t_close, float(t),
                          self.book_ts[:k], self.bid_px[:k], self.bid_qty[:k], self.ask_px[:k], self.ask_qty[:k],
                          self.tr_ts[:j], self.tr_px[:j], self.tr_qty[:j], self.tr_sign[:j],
                          self.sib_horizon, self.sib_ts[:s], self.sib_bid[:s], self.sib_ask[:s], prior,
                          bts, bb, ba)


@dataclass
class MarketView:
    slug: str
    asset: str
    horizon: str
    t_open: int
    t_close: int
    t: float
    book_ts: np.ndarray
    bid_px: np.ndarray
    bid_qty: np.ndarray
    ask_px: np.ndarray
    ask_qty: np.ndarray
    tr_ts: np.ndarray
    tr_px: np.ndarray
    tr_qty: np.ndarray
    tr_sign: np.ndarray
    sib_horizon: str | None
    sib_ts: np.ndarray
    sib_bid: np.ndarray
    sib_ask: np.ndarray
    prior: list[int]
    best_ts: np.ndarray = field(default_factory=lambda: np.zeros(0))
    best_bid: np.ndarray = field(default_factory=lambda: np.zeros(0))
    best_ask: np.ndarray = field(default_factory=lambda: np.zeros(0))

    @property
    def window_s(self) -> int:
        return self.t_close - self.t_open

    def quote(self, max_age_s: float = 120.0) -> tuple[float, float, float, float] | None:
        """(bid, ask, bid size, ask size) of the newest snapshot, or None if there is no usable
        two-sided quote (missing, crossed, or older than `max_age_s`)."""
        if not self.book_ts.shape[0] or self.t - self.book_ts[-1] > max_age_s:
            return None
        b, a = float(self.bid_px[-1, 0]), float(self.ask_px[-1, 0])
        if not (0.0 < b < a < 1.0):
            return None
        return b, a, float(self.bid_qty[-1, 0]), float(self.ask_qty[-1, 0])

    def best_mids(self, times: np.ndarray) -> np.ndarray:
        """The best-price mid in force at each of `times` (NaN where none, or crossed)."""
        k = np.searchsorted(self.best_ts, times, side="right") - 1
        ok = k >= 0
        kk = np.where(ok, k, 0)
        b = np.where(ok, self.best_bid[kk] if self.best_bid.shape[0] else np.nan, np.nan)
        a = np.where(ok, self.best_ask[kk] if self.best_ask.shape[0] else np.nan, np.nan)
        good = (b > 0) & (b < a) & (a < 1)
        return np.where(good, (a + b) / 2, np.nan)

    def mid_at(self, back_s: float) -> float:
        """Book mid as of `back_s` seconds before t (NaN if none)."""
        k = int(np.searchsorted(self.book_ts, self.t - back_s, side="right")) - 1
        if k < 0:
            return NAN
        b, a = float(self.bid_px[k, 0]), float(self.ask_px[k, 0])
        return (a + b) / 2 if 0.0 < b < a < 1.0 else NAN
