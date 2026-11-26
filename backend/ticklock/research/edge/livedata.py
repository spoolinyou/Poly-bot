"""Live inputs for the algorithm ensemble (DECISIONS D38).

The Engine's recorder hands every row it is about to write (index ticks, spot seconds, book
snapshots, trades) to `LiveStore` as well. The store keeps the last few hours in the same shape the
research loader reads back from the database, so the features computed live are the features the
algorithms were fitted on (tests/test_ensemble.py proves the two agree).
"""

from __future__ import annotations

import bisect
import math
import threading
from collections import defaultdict, deque
from decimal import Decimal
from typing import Any

import numpy as np

from ticklock.research.edge import features
from ticklock.research.edge.config import BOOK_PRE_S, EXCHANGES, HORIZON_S, LOOKBACK_S
from ticklock.research.edge.series import (
    COMP_FFILL_S,
    COMP_WINDOW_S,
    NAN,
    AssetData,
    MarketData,
    composite,
    median_spread,
)

# The composite mid uses a trailing 30-minute median, so the store holds that much more than the
# features look back, plus a margin.
SPAN_S = LOOKBACK_S + 1800 + 600
# The composite at second s depends only on the 30 minutes before it, so the store caches it per
# second and each vote recomputes only the newest RECOMPUTE_S seconds (plus the window they need).
# A spot row that arrives later than that re-opens its second, and the next vote recomputes from it on.
# The recorder's rows arrive on the event loop while a vote computes in a worker thread: a lock guards
# the copy and the cache write, and a per-second version number keeps a second that changed while the
# vote was computing from being cached with the old value.
RECOMPUTE_S = 120
# Book features read the last 60 s of snapshots plus the one in force before them; the sibling gap
# needs a snapshot from the last 120 s. Trades are read from the window's open. Keep a margin over
# both, so a 1-day window's books don't pile up for a day (up to 4 snapshots a second).
BOOK_KEEP_S = 180
TRADE_KEEP_S = max(HORIZON_S.values()) + BOOK_PRE_S + 60
_TRIM_BATCH = 64


class _NoLock:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


_NOLOCK = _NoLock()
_EX = {e: k for k, e in enumerate(EXCHANGES)}


def _f(x: Any) -> float:
    if x is None:
        return NAN
    try:
        return float(x)
    except (TypeError, ValueError):
        return NAN


class _AssetRing:
    """One asset on a 1-second ring of SPAN_S slots; a slot belongs to one second at a time."""

    def __init__(self) -> None:
        n = SPAN_S
        self.sec = np.full(n, -1, dtype=np.int64)
        self.index = np.full(n, NAN)
        self.avail = np.full(n, NAN)
        self.mid = np.full((len(EXCHANGES), n), NAN)
        self.spr = np.full((len(EXCHANGES), n), NAN)
        self.buy = np.zeros(n)
        self.sell = np.zeros(n)
        self.c_sec = np.full(n, -1, dtype=np.int64)     # second whose composite/spread is cached
        self.c_comp = np.full(n, NAN)
        self.c_spread = np.full(n, NAN)
        self.ver = np.zeros(n, dtype=np.int64)          # bumped whenever a second's spot data changes

    def _slot(self, second: int) -> int:
        """The slot for `second`, or -1 when the slot already holds a newer second (out-of-order rows,
        e.g. while seeding from the database, must never wipe newer data)."""
        i = second % SPAN_S
        if self.sec[i] > second:
            return -1
        if self.sec[i] != second:
            self.ver[i] += 1
            self.sec[i] = second
            self.index[i] = self.avail[i] = NAN
            self.mid[:, i] = self.spr[:, i] = NAN
            self.buy[i] = self.sell[i] = 0.0
        return i

    def put_index(self, second: int, value: float, received_s: float) -> None:
        i = self._slot(second)
        if i >= 0 and not math.isfinite(self.index[i]):       # the database keeps the first tick of a second
            self.index[i], self.avail[i] = value, received_s

    def put_spot(self, second: int, exchange: str, bid: float, ask: float, buy: float, sell: float) -> None:
        i = self._slot(second)
        if i < 0:
            return
        self.c_sec[i] = -1
        self.ver[i] += 1
        k = _EX.get(exchange)
        if k is not None and math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask:
            self.mid[k, i] = (ask + bid) / 2
            self.spr[k, i] = (ask - bid) / ((ask + bid) / 2)
        self.buy[i] += buy if math.isfinite(buy) else 0.0
        self.sell[i] += sell if math.isfinite(sell) else 0.0

    def asset_data(self, asset: str, lo: int, hi: int, lock: threading.Lock | None = None) -> AssetData:
        secs = np.arange(lo, hi, dtype=np.int64)
        idx = secs % SPAN_S
        n = secs.shape[0]
        with lock or _NOLOCK:                            # copy everything at one instant
            ok = self.sec[idx] == secs
            index = np.where(ok, self.index[idx], NAN)
            avail = np.where(ok, self.avail[idx], NAN)
            mid = np.where(ok[None, :], self.mid[:, idx], NAN)
            spr = np.where(ok[None, :], self.spr[:, idx], NAN)
            buy = np.where(ok, self.buy[idx], 0.0)
            sell = np.where(ok, self.sell[idx], 0.0)
            cached = self.c_sec[idx] == secs
            comp, spread = self.c_comp[idx].copy(), self.c_spread[idx].copy()
            ver = self.ver[idx].copy()
        cached[max(0, n - RECOMPUTE_S):] = False
        miss = np.flatnonzero(~cached)
        first = int(miss[0]) if miss.size else n
        if first < n:
            start = max(0, first - COMP_WINDOW_S - COMP_FFILL_S)
            comp[first:] = composite(mid[:, start:])[first - start:]
            spread[first:] = median_spread(spr[:, first:])
            with lock or _NOLOCK:
                # cache only up to the first second that changed while this was computing
                changed = np.flatnonzero(self.ver[idx[first:]] != ver[first:])
                upto = first + (int(changed[0]) if changed.size else n - first)
                keep = idx[first:upto]
                self.c_comp[keep], self.c_spread[keep], self.c_sec[keep] = (comp[first:upto], spread[first:upto],
                                                                            secs[first:upto])
        return AssetData(asset, lo, index, avail, mid, spr, buy, sell, given_comp=comp, given_spread=spread)

    def coverage(self, lo: int, hi: int) -> float:
        """Share of seconds in [lo, hi) with a spot mid from at least one exchange."""
        secs = np.arange(lo, hi, dtype=np.int64)
        idx = secs % SPAN_S
        have = (self.sec[idx] == secs) & np.isfinite(self.mid[:, idx]).any(axis=0)
        return float(have.mean()) if secs.size else 0.0

    def index_at(self, second: int) -> float | None:
        i = second % SPAN_S
        v = float(self.index[i])
        return v if self.sec[i] == second and math.isfinite(v) else None


class _Book:
    def __init__(self) -> None:
        self.ts: list[float] = []
        self.rows: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        self.tr: list[tuple[float, float, float, float]] = []
        # best bid / ask of every snapshot, kept as long as trades (the crowd-drift features look back
        # to the window's open; full books are trimmed to a few minutes)
        self.best: list[tuple[float, float, float]] = []


def _levels(raw: list[Any], reverse: bool) -> tuple[np.ndarray, np.ndarray]:
    px, qty = np.full(10, NAN), np.full(10, NAN)
    pairs = sorted(((_f(p), _f(q)) for p, q in raw or []), reverse=reverse)[:10]
    for j, (p, q) in enumerate(pairs):
        px[j], qty[j] = p, q
    return px, qty


class LiveStore:
    def __init__(self) -> None:
        self.assets: dict[str, _AssetRing] = defaultdict(_AssetRing)
        self.books: dict[str, _Book] = defaultdict(_Book)
        self.results: dict[tuple[str, str], deque[tuple[int, int]]] = defaultdict(lambda: deque(maxlen=8))
        self.lock = threading.Lock()        # rows arrive on the event loop; votes compute in a thread
        # Kraken perpetual 1-minute candles per coin (open time s, close), replaced on every fetch
        self.perp: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    # ---------------------------------------------------------------- the recorder's rows
    def on_rows(self, kind: str, rows: list[dict[str, Any]]) -> None:
        if kind in ("index", "spot"):
            with self.lock:
                self._on_rows(kind, rows)
        else:
            self._on_rows(kind, rows)        # books and trades are only read on the event loop

    def _on_rows(self, kind: str, rows: list[dict[str, Any]]) -> None:
        for r in rows:
            if kind == "index":
                v = _f(r["value"])
                if math.isfinite(v):
                    self.assets[r["asset"]].put_index(int(r["ts"].timestamp()), v, r["received_ms"] / 1000.0)
            elif kind == "spot":
                self.assets[r["symbol"]].put_spot(int(r["ts"].timestamp()), r["exchange"], _f(r["bid"]), _f(r["ask"]),
                                                  _f(r["buy_vol"]), _f(r["sell_vol"]))
            elif kind == "book":
                b = self.books[r["slug"]]
                bp, bq = _levels(r["bids"], True)
                ap, aq = _levels(r["asks"], False)
                ts = r["ts"].timestamp()
                b.ts.append(ts)
                b.rows.append((bp, bq, ap, aq))
                cut = bisect.bisect_right(b.ts, ts - BOOK_KEEP_S) - 1      # keep the snapshot in force then
                if cut >= _TRIM_BATCH:
                    del b.ts[:cut], b.rows[:cut]
                b.best.append((ts, float(bp[0]), float(ap[0])))
                if len(b.best) > _TRIM_BATCH and b.best[_TRIM_BATCH][0] < ts - TRADE_KEEP_S:
                    keep = bisect.bisect_left([x[0] for x in b.best], ts - TRADE_KEEP_S) - 1
                    if keep > 0:
                        del b.best[:keep]
            elif kind == "trade":
                side = str(r.get("taker_side") or "")
                sign = 1.0 if "BUY" in side else (-1.0 if "SELL" in side else 0.0)
                tr = self.books[r["slug"]].tr
                ts = r["ts"].timestamp()
                tr.append((ts, _f(r["price"]), _f(r["qty"]), sign))
                if len(tr) > _TRIM_BATCH and tr[_TRIM_BATCH][0] < ts - TRADE_KEEP_S:
                    keep = bisect.bisect_left([x[0] for x in tr], ts - TRADE_KEEP_S)
                    del tr[:keep]

    def result(self, asset: str, horizon: str, t_close: int, outcome: str) -> None:
        """A window's result. A later report for the same window (the venue's settlement after the
        Engine's own reading of the index) replaces the earlier one."""
        q = self.results[(asset, horizon)]
        ordered = sorted([x for x in q if x[0] != t_close] + [(t_close, 1 if outcome == "UP" else -1)])
        q.clear()
        q.extend(ordered)

    def has_result(self, asset: str, horizon: str, t_close: int) -> bool:
        return any(tc == t_close for tc, _ in self.results.get((asset, horizon), ()))

    def index_at(self, asset: str, second: int) -> float | None:
        with self.lock:
            return self.assets[asset].index_at(second) if asset in self.assets else None

    def coverage(self, asset: str, t: int) -> float:
        """Share of the last LOOKBACK_S seconds with spot data: the slow indicators need all of it, so
        a vote made before the store has filled up (seeding failed, a coin just added) is not used."""
        with self.lock:
            return self.assets[asset].coverage(t - LOOKBACK_S, t) if asset in self.assets else 0.0

    def forget(self, slug: str) -> None:
        self.books.pop(slug, None)

    # ---------------------------------------------------------------- building research shapes
    def set_perp(self, asset: str, t: np.ndarray, close: np.ndarray) -> None:
        with self.lock:
            self.perp[asset] = (np.asarray(t, dtype=np.int64), np.asarray(close, dtype=float))

    def asset_data(self, asset: str, t: int) -> AssetData:
        with self.lock:
            ring = self.assets[asset]
            perp = self.perp.get(asset)
        a = ring.asset_data(asset, t - SPAN_S + 600, t + 1, self.lock)
        if perp is not None:
            a.perp_t, a.perp_close = perp
        return a

    def market_data(self, slug: str, asset: str, horizon: str, t_open: int, t_close: int,
                    sibling: tuple[str, str, int] | None = None) -> MarketData:
        """`sibling`: (slug, horizon, t_open) of the shortest longer window ending at the same time."""
        b = self.books.get(slug) or _Book()
        lo = t_open - BOOK_PRE_S
        keep = [i for i, ts in enumerate(b.ts) if ts >= lo]
        def stack(j: int) -> np.ndarray:
            return np.vstack([b.rows[i][j] for i in keep]) if keep else np.zeros((0, 10))
        tr = [x for x in b.tr if x[0] >= lo]
        md = MarketData(slug, asset, horizon, t_open, t_close, NAN, "UP", 0.0,
                        np.asarray([b.ts[i] for i in keep], dtype=float), stack(0), stack(1), stack(2), stack(3),
                        np.asarray([x[0] for x in tr], dtype=float), np.asarray([x[1] for x in tr], dtype=float),
                        np.asarray([x[2] for x in tr], dtype=float), np.asarray([x[3] for x in tr], dtype=float),
                        prior=[x for x in self.results.get((asset, horizon), ()) if x[0] <= t_open][-5:])
        best = [x for x in b.best if x[0] >= lo]
        if best:
            md.best_ts = np.asarray([x[0] for x in best], dtype=float)
            md.best_bid = np.asarray([x[1] for x in best], dtype=float)
            md.best_ask = np.asarray([x[2] for x in best], dtype=float)
        if sibling is not None:
            sb = self.books.get(sibling[0])
            if sb is not None:
                sel = [i for i, ts in enumerate(sb.ts) if ts >= lo - 60
                       and math.isfinite(sb.rows[i][0][0]) and math.isfinite(sb.rows[i][2][0])]
                md.sib_horizon = sibling[1]
                md.sib_ts = np.asarray([sb.ts[i] for i in sel], dtype=float)
                md.sib_bid = np.asarray([sb.rows[i][0][0] for i in sel], dtype=float)
                md.sib_ask = np.asarray([sb.rows[i][2][0] for i in sel], dtype=float)
        return md

    def features_for(self, mds: list[MarketData], t: int) -> dict[str, dict[str, float]]:
        """Every feature for each market at second t, as the research computes them."""
        assets = {md.asset for md in mds} | ({"btc"} if any(md.asset != "btc" for md in mds) else set())
        data = {a: self.asset_data(a, t) for a in assets}
        out = {}
        for md in mds:
            if t >= md.t_open + 2 and (not md.prior or md.prior[-1][0] != md.t_open):
                # the window just before is not known yet: no streak rather than one shifted by a window
                md.prior = []
            btc = data["btc"].view(t) if md.asset != "btc" else None
            out[md.slug] = features.compute(features.Ctx(t, md.view(t), data[md.asset].view(t), btc))
        return out


def seed_rows_from_asset(asset: AssetData) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(index rows, spot rows) shaped like the recorder's, from research arrays — used to seed the
    store from the database at start-up and by the tests."""
    from datetime import UTC, datetime
    idx, spot = [], []
    for i in range(asset.n):
        ts = datetime.fromtimestamp(asset.t0 + i, UTC)
        if math.isfinite(asset.index[i]):
            idx.append({"asset": asset.asset, "ts": ts, "value": float(asset.index[i]),
                        "received_ms": round(float(asset.index_avail[i]) * 1000)})
        first = True
        for k, ex in enumerate(EXCHANGES):
            m, s = asset.ex_mid[k, i] if k < asset.ex_mid.shape[0] else NAN, \
                asset.ex_spread[k, i] if k < asset.ex_spread.shape[0] else NAN
            if not math.isfinite(m) and not first:
                continue
            half = s / 2 if math.isfinite(s) else NAN
            spot.append({"exchange": ex, "symbol": asset.asset, "ts": ts,
                         "bid": Decimal(str(m * (1 - half))) if math.isfinite(m) and math.isfinite(half) else None,
                         "ask": Decimal(str(m * (1 + half))) if math.isfinite(m) and math.isfinite(half) else None,
                         "buy_vol": float(asset.buy[i]) if first else 0.0,
                         "sell_vol": float(asset.sell[i]) if first else 0.0})
            first = False
    return idx, spot


def horizon_s(h: str) -> int:
    return HORIZON_S.get(h, 0)
