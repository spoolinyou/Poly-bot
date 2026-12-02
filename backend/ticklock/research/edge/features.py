"""Every candidate feature, computed from views only (see series.py for the leak rule).

Sign convention: a *directional* feature ("dir") is positive when it points to UP. A *state*
feature ("state") has no direction (spread, volatility, time left); it is tested multiplied by the
side the market price favours — "does the favourite win more or less often than priced when …".
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import numpy as np
from scipy.special import ndtr, ndtri

from ticklock.research.edge.config import AVG_WINDOW_TERM, HORIZON_S
from ticklock.research.edge.series import NAN, AssetView, MarketView

_NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Spec:
    name: str
    group: str          # the brief's feature group
    kind: str           # dir | state
    what: str           # plain words


SPECS: list[Spec] = []


def _s(name: str, group: str, kind: str, what: str) -> None:
    SPECS.append(Spec(name, group, kind, what))


G1, G2, G3, G4, G5, G6, G7, G8, G9 = ("1 order flow & book", "2 lead-lag", "3 position in window",
                                      "4 time structure", "5 volatility state", "6 derivatives",
                                      "7 classic indicators", "8 streaks & regimes", "9 custom")

for h in (1, 5, 15, 60):
    _s(f"pm_ofi_{h}s", G1, "dir", f"Polymarket book: order-flow imbalance at the best bid/ask over {h} s, per unit of depth")
for h in (15, 60):
    _s(f"pm_mlofi_{h}s", G1, "dir", f"Polymarket book: order-flow imbalance over the best 5 levels, {h} s")
_s("pm_imb_l1", G1, "dir", "Polymarket book: (bid size − ask size) / total at the best prices")
_s("pm_imb_l5", G1, "dir", "Polymarket book: size imbalance over 5 levels")
_s("pm_imb_l10", G1, "dir", "Polymarket book: size imbalance over 10 levels")
_s("pm_micro_minus_mid", G1, "dir", "Polymarket book: size-weighted price minus the mid")
_s("pm_slope_imb", G1, "dir", "Polymarket book: depth per cent of price, bids vs asks")
_s("pm_mid_ret_15s", G1, "dir", "Polymarket mid: change over the last 15 s")
_s("pm_mid_ret_60s", G1, "dir", "Polymarket mid: change over the last 60 s")
_s("pm_mid_ret_open", G1, "dir", "Crowd drift: Polymarket mid now minus at the window's open")
_s("pm_range_pos", G1, "dir", "Crowd drift: where the mid sits in its high–low range since the open (−1 low … +1 high)")
_s("pm_mid_dev_120s", G1, "dir", "Crowd drift: mid minus its average over the last 2 minutes")
_s("pm_spread", G1, "state", "Polymarket book: spread in dollars")
_s("pm_depth5", G1, "state", "Polymarket book: log of size over 5 levels, both sides")
for h in (5, 15, 60):
    _s(f"pmt_flow_{h}s", G1, "dir", f"Polymarket trades: signed taker volume share, {h} s")
_s("pmt_cvd", G1, "dir", "Polymarket trades: signed volume share since the window opened")
_s("pmt_large_share", G1, "dir", "Polymarket trades: signed share of 60 s volume in large trades (≥ 5× the median)")
_s("pmt_rate_60s", G1, "state", "Polymarket trades: trades per second over 60 s")
for h in (5, 15, 60):
    _s(f"sp_flow_{h}s", G1, "dir", f"Spot exchanges: signed taker volume share, {h} s")
_s("sp_cvd", G1, "dir", "Spot exchanges: signed volume share since the window opened")
_s("sp_flow_z60", G1, "dir", "Spot exchanges: net taker volume over 60 s relative to a normal minute")
_s("sp_rate", G1, "state", "Spot exchanges: 60 s volume relative to a normal minute")
_s("sp_spread", G1, "state", "Spot exchanges: median relative spread (basis points)")

_s("ll_raw_minus_index_z", G2, "dir", "Spot now vs the 60 s settlement average (the move the index has not shown yet)")
for h in (5, 15, 60):
    _s(f"ll_ret_{h}s", G2, "dir", f"Spot return over {h} s in volatility units")
_s("ll_btc_ret_15s", G2, "dir", "BTC spot return over 15 s (ETH/SOL/XRP markets only)")
_s("ll_btc_ret_60s", G2, "dir", "BTC spot return over 60 s (ETH/SOL/XRP markets only)")
_s("ll_btc_pos_z", G2, "dir", "Where BTC stands against its own price to beat in the same window (ETH/SOL/XRP only)")

_s("pos_z", G3, "dir", "Distance from the price to beat in volatility units, with time left (spot-based)")
_s("pos_z_index", G3, "dir", "The same using the settlement index only")
_s("pos_runup", G3, "dir", "Largest rise plus largest fall so far, in volatility units")
_s("pos_frac", G3, "state", "Fraction of the window elapsed")
_s("pos_crossings", G3, "state", "Times the index has crossed the price to beat")
_s("pos_maxmove_ratio", G3, "state", "Largest move so far relative to the move still expected")

_s("tm_sec_to_q15", G4, "state", "Seconds to the next quarter-hour")
_s("tm_sec_to_hour", G4, "state", "Seconds to the next hour")
_s("tm_hour_sin", G4, "dir", "Hour of day (sine)")
_s("tm_hour_cos", G4, "dir", "Hour of day (cosine)")
_s("tm_dow_weekend", G4, "state", "Weekend")
_s("tm_us_session", G4, "state", "US stock market open (9:30–16:00 New York)")
_s("tm_us_open_30m", G4, "state", "Within 30 minutes after the US open")
_s("tm_us_close_30m", G4, "state", "Within 30 minutes before the US close")

_s("vol_1m", G5, "state", "Realised volatility over 1 minute (basis points per second)")
_s("vol_5m", G5, "state", "Realised volatility over 5 minutes")
_s("vol_1h", G5, "state", "Realised volatility over 1 hour")
_s("vol_ratio", G5, "state", "Short (1 min) over long (1 h) volatility")
_s("vol_of_vol", G5, "state", "How much minute-by-minute volatility itself varies over the hour")
_s("vol_jump_abs", G5, "state", "Largest 5 s move in the last minute, in volatility units")
_s("vol_jump_signed", G5, "dir", "The same with its direction (continuation or reversal after a jump)")

_s("dv_basis_dev", G6, "dir", "Perpetual future (Kraken) premium over spot, versus its last-hour median")
_s("dv_perp_lead", G6, "dir", "Perpetual future's last 1-minute return minus spot's")

_s("ci_rsi7", G7, "dir", "RSI(7) on 1-minute bars, centred")
_s("ci_rsi14", G7, "dir", "RSI(14), centred")
_s("ci_stoch14", G7, "dir", "Stochastic %K(14), centred")
_s("ci_willr14", G7, "dir", "Williams %R(14), centred (the same number as Stochastic %K)")
_s("ci_macd_hist", G7, "dir", "MACD(12,26,9) histogram in volatility units")
_s("ci_roc5", G7, "dir", "Rate of change over 5 minutes")
_s("ci_roc15", G7, "dir", "Rate of change over 15 minutes")
_s("ci_cci20", G7, "dir", "Commodity channel index (20)")
_s("ci_ema_dist21", G7, "dir", "Price minus EMA(21)")
_s("ci_ema_dist50", G7, "dir", "Price minus EMA(50)")
_s("ci_ema9_21", G7, "dir", "EMA(9) minus EMA(21)")
_s("ci_vwap_dist", G7, "dir", "Price minus the 60-minute volume-weighted average price")
_s("ci_boll_pos", G7, "dir", "Position inside the Bollinger bands (20, 2)")
_s("ci_boll_width", G7, "state", "Bollinger band width")
_s("ci_keltner_pos", G7, "dir", "Position inside the Keltner channel")
_s("ci_atr14", G7, "state", "Average true range (14), relative to price")
_s("ci_adx14", G7, "state", "ADX(14): trend strength")
_s("ci_di_diff", G7, "dir", "+DI minus −DI (14)")
_s("ci_donchian_pos", G7, "dir", "Position inside the 20-minute high–low range")
_s("ci_obv_slope", G7, "dir", "On-balance volume over 20 minutes, as a share of volume")
_s("ci_mfi14", G7, "dir", "Money-flow index (14), centred")
_s("ci_vol_spike", G7, "state", "Last minute's volume relative to the 20-minute average")
# scalping indicators (D53): 15-second and 1-minute bars
_s("sc_ema9_21_15s", G7, "dir", "Fast trend: EMA(9) minus EMA(21) on 15-second bars")
_s("sc_hma_slope", G7, "dir", "Fast trend: slope of the Hull moving average (21) on 15-second bars")
_s("sc_supertrend", G7, "dir", "Fast trend: Supertrend (10, 3) on 1-minute bars — side times distance in ATRs")
_s("sc_psar", G7, "dir", "Fast trend: Parabolic SAR (0.02, 0.2) on 1-minute bars — side times distance in ATRs")
_s("sc_stochrsi", G7, "dir", "Fast oscillator: Stochastic RSI (14, 14) on 1-minute bars, centred")
_s("sc_willr_15s", G7, "dir", "Fast oscillator: Williams %R over 20 bars of 15 seconds, centred")
_s("sc_rsi_15s", G7, "dir", "Fast oscillator: RSI(14) on 15-second bars, centred")
_s("sc_fisher", G7, "dir", "Fast oscillator: Fisher transform (10) of 1-minute bars")
_s("sc_orb", G3, "dir", "Breakout: where the price sits against the window's first-minute high-low range")
_s("sc_squeeze", G7, "dir", "Breakout: Bollinger squeeze (bands narrow against the last 40 minutes) times the side of the middle band")
_s("sc_donchian5", G7, "dir", "Breakout: position in the last 5 minutes' high-low range")
_s("sc_avwap_open", G3, "dir", "Breakout: price minus the volume-weighted average since the window opened, in volatility units")
_s("htf_ret_5m", G7, "dir", "Higher timeframe: spot return over 5 minutes, in volatility units")
_s("htf_ret_15m", G7, "dir", "Higher timeframe: spot return over 15 minutes, in volatility units")
_s("htf_ret_1h", G7, "dir", "Higher timeframe: spot return over 1 hour, in volatility units")
_s("htf_ret_2h", G7, "dir", "Higher timeframe: spot return over 2 hours, in volatility units")

_s("st_prev1", G8, "dir", "Result of the previous window of the same coin and length")
_s("st_prev3", G8, "dir", "Sum of the previous 3 results")
_s("st_prev5", G8, "dir", "Sum of the previous 5 results")
_s("rg_er_signed", G8, "dir", "Efficiency ratio over 30 minutes with its direction (trend vs range)")
_s("rg_er_30", G8, "state", "Efficiency ratio over 30 minutes")
_s("rg_hurst", G8, "state", "Hurst exponent from the variance ratio (1 vs 10 minute returns)")

_s("cu_lag_score", G9, "dir", "Price lag score: probability implied by spot and volatility minus the Polymarket mid")
_s("cu_lag_closing", G9, "dir", "Change in the price lag score over the last 15 s")
_s("cu_pressure", G9, "dir", "Pressure score: 60 s book order flow per unit of depth, scaled up as time runs out")
_s("cu_xvenue_agree", G9, "dir", "Cross-venue agreement: share of spot exchanges moving the same way over 5 s")
_s("cu_exhaustion", G9, "dir", "Exhaustion: a large 60 s move on falling volume, signed against the move")
_s("cu_sibling_gap", G9, "dir", "Sibling gap: what the longer window ending at the same time implies, minus the mid")
_s("cu_boundary_flow", G9, "dir", "Boundary flow: signed spot volume share within 30 s of the last quarter-hour")

NAMES: tuple[str, ...] = tuple(s.name for s in SPECS)
KIND: dict[str, str] = {s.name: s.kind for s in SPECS}

# Listed in the brief, not computable from what is recorded today (reported as "not recorded").
NOT_RECORDED: list[tuple[str, str, str]] = [
    ("1 order flow & book", "Spot order-flow imbalance, book imbalance, microprice, depth slope",
     "the recorder stores spot best bid/ask and signed volume per second, no sizes and no levels"),
    ("1 order flow & book", "Spot large-trade share", "spot trades are stored as per-second totals"),
    ("4 time structure", "Minutes to scheduled macro releases",
     "no release calendar is recorded, and a few days hold at most one or two releases"),
    ("6 derivatives", "Funding rate, open-interest change, liquidation bursts, long/short ratio",
     "not recorded; funding changes hourly at most, the rest need a 1-second recorder (see the report)"),
    ("8 streaks & regimes", "Two-state hidden Markov regime",
     "not built: efficiency ratio and Hurst exponent cover trend-vs-range; add if either shows anything"),
]


@dataclass
class Ctx:
    t: int
    mv: MarketView
    av: AssetView
    btc: AssetView | None


def _fin(x: float) -> float:
    return float(x) if x is not None and math.isfinite(x) else NAN


def _div(a: float, b: float) -> float:
    return a / b if (math.isfinite(a) and math.isfinite(b) and b != 0) else NAN


def _nanmean_sq(d: np.ndarray, min_n: int) -> float:
    d = d[np.isfinite(d)]
    return float(np.mean(d * d)) if d.shape[0] >= min_n else NAN


def sigma_index(av: AssetView, n: int) -> float:
    """Per-second σ of the raw index (price units) from the venue's 60 s average: σ² = 60·Var(ΔA)."""
    a = av.index[-(n + 1):]
    if a.shape[0] < 30:
        return NAN
    v = _nanmean_sq(np.diff(a), max(20, n // 6))
    return math.sqrt(60.0 * v) if math.isfinite(v) else NAN


def sigma_spot_rel(comp: np.ndarray, n: int) -> float:
    """Per-second relative σ of the spot composite from 5 s returns over the last n seconds."""
    c = comp[-(n + 1):][::-1][::5][::-1]
    if c.shape[0] < 6:
        return NAN
    with np.errstate(all="ignore"):
        v = _nanmean_sq(np.diff(np.log(c)), max(5, n // 30))
    return math.sqrt(v / 5.0) if math.isfinite(v) else NAN


def _aligned_index(av: AssetView) -> np.ndarray:
    """The index series on the spot arrays' clock: same length, last element stamped t − 1.
    (Both arrays start at the same second; the index may hold one more tick, stamped t.)"""
    n = av.comp.shape[0]
    a = av.index
    if a.shape[0] >= n:
        return a[:n]
    return np.concatenate([a, np.full(n - a.shape[0], NAN)])


def observed_open(av: AssetView, t_open: int) -> float:
    """A window's open value as we could see it at av.t: the settlement average stamped at second
    t_open − 1 (the number the venue later stamps as the price to beat), if that tick had arrived."""
    a = _aligned_index(av)
    k = a.shape[0] - 1 - ((av.t - 1) - (t_open - 1))
    return float(a[k]) if 0 <= k < a.shape[0] and math.isfinite(float(a[k])) else NAN


def raw_estimate(av: AssetView) -> tuple[float, float]:
    """(B̂, A): the raw index now = spot composite + its recent offset to the settlement average;
    and the newest settlement average itself."""
    a_al = _aligned_index(av)
    comp = av.comp
    a_last = NAN
    fin = np.flatnonzero(np.isfinite(av.index))
    if fin.shape[0]:
        a_last = float(av.index[fin[-1]])
    if comp.shape[0] < 120 or not math.isfinite(av.last(comp)):
        return NAN, a_last
    w = min(comp.shape[0], 660)
    c = comp[-w:]
    cs = np.cumsum(np.where(np.isfinite(c), c, 0.0))
    cn = np.cumsum(np.isfinite(c).astype(float))
    ma = np.full(w, NAN)
    num = cs[60:] - cs[:-60]
    den = cn[60:] - cn[:-60]
    with np.errstate(all="ignore"):
        ma[60:] = np.where(den >= 30, num / den, NAN)
    diff = a_al[-w:] - ma
    diff = diff[np.isfinite(diff)]
    if diff.shape[0] < 30:
        return NAN, a_last
    return float(comp[-1] + np.median(diff)), a_last


def _ret_z(comp: np.ndarray, h: int, sig_rel: float) -> float:
    if comp.shape[0] <= h:
        return NAN
    a, b = float(comp[-1]), float(comp[-1 - h])
    if not (math.isfinite(a) and math.isfinite(b) and a > 0 and b > 0):
        return NAN
    return _div(math.log(a / b), sig_rel * math.sqrt(h))


def _book_features(mv: MarketView, out: dict[str, float]) -> tuple[float, float]:
    """Polymarket book features; returns (raw 60 s OFI in contracts, mean 5-level depth)."""
    n = mv.book_ts.shape[0]
    names = [k for k in NAMES if k.startswith("pm_")]
    if n == 0:
        out.update(dict.fromkeys(names, NAN))
        return NAN, NAN
    lv = 5
    bp = np.where(np.isfinite(mv.bid_px[:, :lv]), mv.bid_px[:, :lv], -np.inf)
    ap = np.where(np.isfinite(mv.ask_px[:, :lv]), mv.ask_px[:, :lv], np.inf)
    bq = np.nan_to_num(mv.bid_qty[:, :lv])
    aq = np.nan_to_num(mv.ask_qty[:, :lv])
    raw60, depth5 = NAN, NAN
    for h in (1, 5, 15, 60):
        k0 = int(np.searchsorted(mv.book_ts, mv.t - h, side="right"))
        st = max(k0 - 1, 0)
        if n - st < 2:
            e1 = 0.0 if k0 > 0 else NAN        # an older snapshot exists and nothing changed since
            eml = e1
            d1 = dm = 1.0
        else:
            b0, b1, a0, a1 = bp[st:-1], bp[st + 1:], ap[st:-1], ap[st + 1:]
            qb0, qb1, qa0, qa1 = bq[st:-1], bq[st + 1:], aq[st:-1], aq[st + 1:]
            e = (b1 >= b0) * qb1 - (b1 <= b0) * qb0 - (a1 <= a0) * qa1 + (a1 >= a0) * qa0
            e1, eml = float(e[:, 0].sum()), float(e.sum())
            d1 = float((bq[st:, 0] + aq[st:, 0]).mean() / 2) or 1.0
            dm = float((bq[st:].sum(axis=1) + aq[st:].sum(axis=1)).mean() / 2) or 1.0
        out[f"pm_ofi_{h}s"] = _div(e1, d1)
        if h in (15, 60):
            out[f"pm_mlofi_{h}s"] = _div(eml, dm)
        if h == 60:
            raw60, depth5 = eml, dm
    b, a = float(mv.bid_px[-1, 0]), float(mv.ask_px[-1, 0])
    qb, qa = float(bq[-1, 0]), float(aq[-1, 0])
    ok = 0.0 < b < a < 1.0
    mid = (a + b) / 2 if ok else NAN
    out["pm_imb_l1"] = _div(qb - qa, qb + qa)
    for lvl, key in ((5, "pm_imb_l5"), (10, "pm_imb_l10")):
        sb = float(np.nansum(mv.bid_qty[-1, :lvl]))
        sa = float(np.nansum(mv.ask_qty[-1, :lvl]))
        out[key] = _div(sb - sa, sb + sa)
    out["pm_micro_minus_mid"] = _div(a * qb + b * qa, qb + qa) - mid if ok else NAN
    out["pm_spread"] = a - b if ok else NAN
    sb5, sa5 = float(bq[-1].sum()), float(aq[-1].sum())
    out["pm_depth5"] = math.log1p(sb5 + sa5)
    fb = np.flatnonzero(np.isfinite(mv.bid_px[-1, :lv]))
    fa = np.flatnonzero(np.isfinite(mv.ask_px[-1, :lv]))
    if ok and fb.shape[0] and fa.shape[0]:
        slope_b = sb5 / (b - float(mv.bid_px[-1, fb[-1]]) + 0.01)
        slope_a = sa5 / (float(mv.ask_px[-1, fa[-1]]) - a + 0.01)
        out["pm_slope_imb"] = _div(slope_b - slope_a, slope_b + slope_a)
    else:
        out["pm_slope_imb"] = NAN
    out["pm_mid_ret_15s"] = mid - mv.mid_at(15)
    out["pm_mid_ret_60s"] = mid - mv.mid_at(60)
    return raw60, depth5


def _trade_features(mv: MarketView, out: dict[str, float]) -> None:
    ts, q, sg = mv.tr_ts, mv.tr_qty, mv.tr_sign
    for h in (5, 15, 60):
        k = int(np.searchsorted(ts, mv.t - h, side="right"))
        tot = float(q[k:].sum())
        out[f"pmt_flow_{h}s"] = float((q[k:] * sg[k:]).sum()) / tot if tot > 0 else 0.0
    ko = int(np.searchsorted(ts, mv.t_open, side="left"))
    tot = float(q[ko:].sum())
    out["pmt_cvd"] = float((q[ko:] * sg[ko:]).sum()) / tot if tot > 0 else 0.0
    k60 = int(np.searchsorted(ts, mv.t - 60, side="right"))
    tot60 = float(q[k60:].sum())
    if q.shape[0] >= 10 and tot60 > 0:
        big = q[k60:] >= 5.0 * float(np.median(q))
        out["pmt_large_share"] = float((q[k60:] * sg[k60:] * big).sum()) / tot60
    else:
        out["pmt_large_share"] = 0.0
    out["pmt_rate_60s"] = (ts.shape[0] - k60) / 60.0


def _spot_flow(av: AssetView, mv: MarketView, out: dict[str, float]) -> None:
    b, s = np.nan_to_num(av.buy), np.nan_to_num(av.sell)
    n = b.shape[0]
    for h in (5, 15, 60):
        if n < h:
            out[f"sp_flow_{h}s"] = NAN
            continue
        tb, tsell = float(b[-h:].sum()), float(s[-h:].sum())
        out[f"sp_flow_{h}s"] = (tb - tsell) / (tb + tsell) if tb + tsell > 0 else 0.0
    since = int(av.t - mv.t_open)                      # rows stamped t_open … t − 1
    if 0 < since <= n:
        tb, tsell = float(b[-since:].sum()), float(s[-since:].sum())
        out["sp_cvd"] = (tb - tsell) / (tb + tsell) if tb + tsell > 0 else 0.0
    else:
        out["sp_cvd"] = NAN
    if n >= 660:
        normal = float((b[-1800:].sum() + s[-1800:].sum()) / min(n, 1800) * 60.0)
        v60 = float(b[-60:].sum() + s[-60:].sum())
        out["sp_flow_z60"] = _div(float(b[-60:].sum() - s[-60:].sum()), normal)
        out["sp_rate"] = _div(v60, normal)
    else:
        out["sp_flow_z60"] = out["sp_rate"] = NAN
    out["sp_spread"] = av.last(av.spread) * 1e4 if av.spread.shape[0] else NAN


def _ema(x: np.ndarray, n: int) -> np.ndarray:
    a = 2.0 / (n + 1.0)
    out = np.empty_like(x)
    acc = x[0]
    for i in range(x.shape[0]):
        acc = a * x[i] + (1 - a) * acc
        out[i] = acc
    return out


def _wilder(x: np.ndarray, n: int) -> float:
    acc = float(x[:n].mean())
    for v in x[n:]:
        acc = (acc * (n - 1) + float(v)) / n
    return acc


def _rsi(c: np.ndarray, n: int) -> float:
    d = np.diff(c)
    if d.shape[0] < n + 1:
        return NAN
    up, dn = _wilder(np.maximum(d, 0), n), _wilder(np.maximum(-d, 0), n)
    if up + dn == 0:
        return 0.0
    return 100.0 * up / (up + dn) - 50.0


_CLASSIC = [s.name for s in SPECS if s.name.startswith("ci_")] + ["rg_er_signed", "rg_er_30", "rg_hurst",
                                                                  "vol_of_vol"]


def _classic(av: AssetView, out: dict[str, float]) -> None:
    """Classic indicators on 1-minute bars that end exactly at t (the last bar is complete)."""
    comp = av.comp
    bars = 180
    if comp.shape[0] < bars * 60 + 1 or not np.isfinite(comp[-(bars * 60 + 1):]).mean() > 0.9:
        out.update(dict.fromkeys(_CLASSIC, NAN))
        return
    seg = comp[-(bars * 60 + 1):]
    # causal fill inside the lookback so highs/lows are defined
    idx = np.where(np.isfinite(seg), np.arange(seg.shape[0]), 0)
    np.maximum.accumulate(idx, out=idx)
    seg = seg[idx]
    if not np.isfinite(seg).all():
        out.update(dict.fromkeys(_CLASSIC, NAN))
        return
    c = seg[60::60]                                   # closes, length `bars`
    m = seg[1:].reshape(bars, 60)
    hi, lo = m.max(axis=1), m.min(axis=1)
    vol = (np.nan_to_num(av.buy[-bars * 60:]) + np.nan_to_num(av.sell[-bars * 60:])).reshape(bars, 60).sum(axis=1)
    px = float(c[-1])
    r1 = np.diff(np.log(seg[::60]))                   # 1-minute log returns, length `bars`
    sig = float(np.std(r1[-60:]))                     # 1-minute σ (relative)
    unit = px * sig if sig > 0 else NAN               # one minute's typical move in price units
    out["ci_rsi7"], out["ci_rsi14"] = _rsi(c, 7), _rsi(c, 14)
    hh, ll = float(hi[-14:].max()), float(lo[-14:].min())
    k = 100.0 * (px - ll) / (hh - ll) if hh > ll else 50.0
    out["ci_stoch14"] = k - 50.0
    out["ci_willr14"] = (k - 100.0) + 50.0
    e12, e26 = _ema(c, 12), _ema(c, 26)
    macd = e12 - e26
    out["ci_macd_hist"] = _div(float(macd[-1] - _ema(macd, 9)[-1]), unit)
    out["ci_roc5"] = _div(px / float(c[-6]) - 1.0, sig * math.sqrt(5))
    out["ci_roc15"] = _div(px / float(c[-16]) - 1.0, sig * math.sqrt(15))
    tp = (hi + lo + c) / 3.0
    sma_tp = float(tp[-20:].mean())
    mad = float(np.abs(tp[-20:] - sma_tp).mean())
    out["ci_cci20"] = _div(float(tp[-1]) - sma_tp, 0.015 * mad) if mad > 0 else 0.0
    e9, e21, e50 = _ema(c, 9), _ema(c, 21), _ema(c, 50)
    out["ci_ema_dist21"] = _div(px - float(e21[-1]), unit)
    out["ci_ema_dist50"] = _div(px - float(e50[-1]), unit)
    out["ci_ema9_21"] = _div(float(e9[-1] - e21[-1]), unit)
    v60 = float(vol[-60:].sum())
    vwap = float((tp[-60:] * vol[-60:]).sum()) / v60 if v60 > 0 else NAN
    out["ci_vwap_dist"] = _div(px - vwap, unit * math.sqrt(30))
    sma20, sd20 = float(c[-20:].mean()), float(c[-20:].std())
    out["ci_boll_pos"] = _div(px - sma20, 2.0 * sd20) if sd20 > 0 else 0.0
    out["ci_boll_width"] = _div(4.0 * sd20, sma20) * 1e4
    prev_c = c[:-1]
    tr = np.maximum(hi[1:] - lo[1:], np.maximum(np.abs(hi[1:] - prev_c), np.abs(lo[1:] - prev_c)))
    atr10, atr14 = _wilder(tr, 10), _wilder(tr, 14)
    out["ci_keltner_pos"] = _div(px - float(_ema(c, 20)[-1]), 2.0 * atr10)
    out["ci_atr14"] = _div(atr14, px) * 1e4
    up_move, dn_move = hi[1:] - hi[:-1], lo[:-1] - lo[1:]
    pdm = np.where((up_move > dn_move) & (up_move > 0), up_move, 0.0)
    mdm = np.where((dn_move > up_move) & (dn_move > 0), dn_move, 0.0)
    n = 14
    atr_s, p_s, m_s = float(tr[:n].sum()), float(pdm[:n].sum()), float(mdm[:n].sum())
    dx: list[float] = []
    for i in range(n, tr.shape[0]):
        atr_s = atr_s - atr_s / n + float(tr[i])
        p_s = p_s - p_s / n + float(pdm[i])
        m_s = m_s - m_s / n + float(mdm[i])
        pdi, mdi = (100 * p_s / atr_s, 100 * m_s / atr_s) if atr_s > 0 else (0.0, 0.0)
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi > 0 else 0.0)
    out["ci_adx14"] = _wilder(np.asarray(dx), n) if len(dx) > n else NAN
    out["ci_di_diff"] = _div(p_s - m_s, p_s + m_s) if p_s + m_s > 0 else 0.0
    dh, dl = float(hi[-20:].max()), float(lo[-20:].min())
    out["ci_donchian_pos"] = (px - (dh + dl) / 2) / ((dh - dl) / 2) if dh > dl else 0.0
    dv = np.sign(np.diff(c[-21:])) * vol[-20:]
    v20 = float(vol[-20:].sum())
    out["ci_obv_slope"] = float(dv.sum()) / v20 if v20 > 0 else 0.0
    dtp = np.diff(tp[-15:])
    mf = tp[-14:] * vol[-14:]
    pos, neg = float(mf[dtp > 0].sum()), float(mf[dtp < 0].sum())
    out["ci_mfi14"] = 100.0 * pos / (pos + neg) - 50.0 if pos + neg > 0 else 0.0
    out["ci_vol_spike"] = _div(float(vol[-1]), float(vol[-20:].mean()))
    path = float(np.abs(np.diff(c[-31:])).sum())
    er = (px - float(c[-31])) / path if path > 0 else 0.0
    out["rg_er_signed"], out["rg_er_30"] = er, abs(er)
    r10 = np.diff(np.log(seg[::600]))
    v1, v10 = float(np.var(r1)), float(np.var(r10))
    out["rg_hurst"] = 0.5 + math.log(v10 / (10.0 * v1)) / (2.0 * math.log(10.0)) if v1 > 0 and v10 > 0 else NAN
    rv = np.sqrt(np.maximum((np.diff(np.log(seg[-3601:][::5])) ** 2).reshape(60, 12).sum(axis=1), 0.0))
    out["vol_of_vol"] = _div(float(rv.std()), float(rv.mean()))


_SCALP = [s.name for s in SPECS if s.name.startswith("sc_")]


def _wma(x: np.ndarray, n: int) -> np.ndarray:
    w = np.arange(1, n + 1, dtype=float)
    return np.convolve(x, w[::-1] / w.sum(), mode="valid")


def _atr(hi: np.ndarray, lo: np.ndarray, c: np.ndarray, n: int) -> np.ndarray:
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev), np.abs(lo - prev)))
    out = np.empty_like(tr)
    acc = float(tr[:n].mean())
    for i in range(tr.shape[0]):
        acc = acc if i < n else (acc * (n - 1) + float(tr[i])) / n
        out[i] = acc
    return out


def _supertrend(hi: np.ndarray, lo: np.ndarray, c: np.ndarray, atr: np.ndarray, mult: float) -> tuple[int, float]:
    hl2 = (hi + lo) / 2
    up_b, dn_b = hl2 - mult * atr, hl2 + mult * atr
    fu, fd, d = float(up_b[0]), float(dn_b[0]), 1
    for i in range(1, c.shape[0]):
        fu = max(float(up_b[i]), fu) if c[i - 1] > fu else float(up_b[i])
        fd = min(float(dn_b[i]), fd) if c[i - 1] < fd else float(dn_b[i])
        if d == 1 and c[i] < fu:
            d = -1
        elif d == -1 and c[i] > fd:
            d = 1
    return d, (fu if d == 1 else fd)


def _psar(hi: np.ndarray, lo: np.ndarray, step: float = 0.02, top: float = 0.2) -> tuple[int, float]:
    d, sar, ep, af = 1, float(lo[0]), float(hi[0]), step
    for i in range(1, hi.shape[0]):
        sar = sar + af * (ep - sar)
        if d == 1:
            sar = min(sar, float(lo[i - 1]), float(lo[max(i - 2, 0)]))
            if lo[i] < sar:
                d, sar, ep, af = -1, ep, float(lo[i]), step
            elif hi[i] > ep:
                ep, af = float(hi[i]), min(af + step, top)
        else:
            sar = max(sar, float(hi[i - 1]), float(hi[max(i - 2, 0)]))
            if hi[i] > sar:
                d, sar, ep, af = 1, ep, float(hi[i]), step
            elif lo[i] < ep:
                ep, af = float(lo[i]), min(af + step, top)
    return d, sar


def _rsi_series(c: np.ndarray, n: int) -> np.ndarray:
    d = np.diff(c)
    up, dn = np.maximum(d, 0), np.maximum(-d, 0)
    out = np.full(d.shape[0], np.nan)
    if d.shape[0] < n:
        return out
    au, ad = float(up[:n].mean()), float(dn[:n].mean())
    for i in range(n - 1, d.shape[0]):
        if i >= n:
            au, ad = (au * (n - 1) + float(up[i])) / n, (ad * (n - 1) + float(dn[i])) / n
        out[i] = 100.0 * au / (au + ad) if au + ad > 0 else 50.0
    return out


def _scalping(av: AssetView, mv: MarketView, out: dict[str, float]) -> None:
    """Scalping indicators (D53): fast trend, fast oscillators and breakouts, on bars that end at t."""
    comp = av.comp
    if comp.shape[0] < 3601 or not np.isfinite(comp[-3601:]).mean() > 0.9:
        out.update(dict.fromkeys(_SCALP, NAN))
        return
    seg = comp[-3601:]
    idx = np.where(np.isfinite(seg), np.arange(seg.shape[0]), 0)
    np.maximum.accumulate(idx, out=idx)
    seg = seg[idx]
    if not np.isfinite(seg).all():
        out.update(dict.fromkeys(_SCALP, NAN))
        return
    px = float(seg[-1])
    # 1-minute bars over the hour, 15-second bars over the last 30 minutes
    c1 = seg[::60]
    m1 = seg[1:].reshape(60, 60)
    hi1, lo1 = m1.max(axis=1), m1.min(axis=1)
    cl1 = c1[1:]
    s15 = seg[-1801:]
    c15 = s15[::15]
    m15 = s15[1:].reshape(120, 15)
    hi15, lo15 = m15.max(axis=1), m15.min(axis=1)
    sig1 = float(np.std(np.diff(np.log(c1))))
    sig15 = float(np.std(np.diff(np.log(c15))))
    unit15 = px * sig15
    # fast trend
    out["sc_ema9_21_15s"] = _div(float(_ema(c15, 9)[-1] - _ema(c15, 21)[-1]), unit15)
    hma = _wma(2 * _wma(c15, 10)[-(c15.shape[0] - 20):] - _wma(c15, 21), 4)
    out["sc_hma_slope"] = _div(float(hma[-1] - hma[-2]), unit15) if hma.shape[0] >= 2 else NAN
    atr = _atr(hi1, lo1, cl1, 10)
    a_now = float(atr[-1])
    d_st, line = _supertrend(hi1, lo1, cl1, atr, 3.0)
    out["sc_supertrend"] = d_st * min(_div(abs(px - line), a_now), 3.0) if a_now > 0 else 0.0
    d_ps, sar = _psar(hi1, lo1)
    out["sc_psar"] = d_ps * min(_div(abs(px - sar), a_now), 3.0) if a_now > 0 else 0.0
    # fast oscillators
    rs = _rsi_series(c1, 14)[-14:]
    rs = rs[np.isfinite(rs)]
    out["sc_stochrsi"] = ((float(rs[-1]) - float(rs.min())) / (float(rs.max()) - float(rs.min())) - 0.5
                          if rs.shape[0] >= 2 and rs.max() > rs.min() else 0.0)
    hh, ll = float(hi15[-20:].max()), float(lo15[-20:].min())
    out["sc_willr_15s"] = (px - ll) / (hh - ll) - 0.5 if hh > ll else 0.0
    out["sc_rsi_15s"] = _rsi(c15, 14) / 50.0
    hl2 = (hi1 + lo1) / 2
    v = f = 0.0
    for i in range(9, hl2.shape[0]):
        w = hl2[i - 9:i + 1]
        mx, mn = float(w.max()), float(w.min())
        x = 2.0 * ((float(hl2[i]) - mn) / (mx - mn) - 0.5) if mx > mn else 0.0
        v = max(-0.999, min(0.999, 0.33 * x + 0.67 * v))
        f = 0.5 * math.log((1 + v) / (1 - v)) + 0.5 * f
    out["sc_fisher"] = max(-3.0, min(3.0, f))
    # breakouts
    elapsed = int(av.t - mv.t_open)
    orb = NAN
    if 75 <= elapsed <= comp.shape[0]:
        first = comp[-elapsed:][:60]
        first = first[np.isfinite(first)]
        if first.shape[0] >= 30:
            h, lw = float(first.max()), float(first.min())
            orb = max(-3.0, min(3.0, (px - (h + lw) / 2) / ((h - lw) / 2))) if h > lw else 0.0
    out["sc_orb"] = orb
    widths = np.asarray([float(np.std(cl1[i - 20:i])) for i in range(20, cl1.shape[0] + 1)])
    sma20 = float(cl1[-20:].mean())
    if widths.shape[0] >= 10 and widths.max() > widths.min():
        rank = float((widths[:-1] < widths[-1]).mean())
        out["sc_squeeze"] = (1.0 if px >= sma20 else -1.0) * (1.0 - rank)
    else:
        out["sc_squeeze"] = 0.0
    last5 = seg[-300:]
    h5, l5 = float(last5.max()), float(last5.min())
    out["sc_donchian5"] = (px - (h5 + l5) / 2) / ((h5 - l5) / 2) if h5 > l5 else 0.0
    vw = NAN
    if 30 <= elapsed <= comp.shape[0]:
        p_ = comp[-elapsed:]
        q_ = np.nan_to_num(av.buy[-elapsed:]) + np.nan_to_num(av.sell[-elapsed:])
        ok = np.isfinite(p_)
        if ok.sum() >= 20:
            qq = q_[ok]
            vwap = float((p_[ok] * qq).sum() / qq.sum()) if qq.sum() > 0 else float(p_[ok].mean())
            vw = _div(px - vwap, px * (sig1 / math.sqrt(60.0)) * math.sqrt(elapsed))
    out["sc_avwap_open"] = vw


def _crowd(mv: MarketView, out: dict[str, float]) -> None:
    t = mv.t
    now = float(mv.best_mids(np.asarray([t]))[0]) if mv.best_ts.shape[0] else NAN
    at_open = float(mv.best_mids(np.asarray([float(mv.t_open)]))[0]) if mv.best_ts.shape[0] else NAN
    out["pm_mid_ret_open"] = now - at_open
    rng = NAN
    if math.isfinite(now) and t > mv.t_open:
        path = mv.best_mids(np.arange(float(mv.t_open), t + 1e-9, 5.0))
        path = path[np.isfinite(path)]
        if path.shape[0] >= 3:
            hi, lo = float(path.max()), float(path.min())
            rng = (now - (hi + lo) / 2) / ((hi - lo) / 2) if hi - lo >= 0.01 else 0.0
    out["pm_range_pos"] = max(-1.0, min(1.0, rng)) if math.isfinite(rng) else NAN
    recent = mv.best_mids(t - np.arange(0.0, 120.0, 5.0)) if mv.best_ts.shape[0] else np.zeros(0)
    recent = recent[np.isfinite(recent)]
    out["pm_mid_dev_120s"] = now - float(recent.mean()) if recent.shape[0] >= 12 and math.isfinite(now) else NAN


def _time_features(t: int, out: dict[str, float]) -> None:
    out["tm_sec_to_q15"] = float((900 - t % 900) % 900)
    out["tm_sec_to_hour"] = float((3600 - t % 3600) % 3600)
    dt = datetime.fromtimestamp(t, UTC)
    hod = dt.hour + dt.minute / 60.0
    out["tm_hour_sin"], out["tm_hour_cos"] = math.sin(2 * math.pi * hod / 24), math.cos(2 * math.pi * hod / 24)
    out["tm_dow_weekend"] = 1.0 if dt.weekday() >= 5 else 0.0
    ny = dt.astimezone(_NY)
    mins = ny.hour * 60 + ny.minute
    weekday = ny.weekday() < 5
    out["tm_us_session"] = 1.0 if weekday and 570 <= mins < 960 else 0.0
    out["tm_us_open_30m"] = 1.0 if weekday and 570 <= mins < 600 else 0.0
    out["tm_us_close_30m"] = 1.0 if weekday and 930 <= mins < 960 else 0.0


def compute(ctx: Ctx) -> dict[str, float]:
    """All features for one market at decision second ctx.t. Missing inputs give NaN, never a guess."""
    mv, av, t = ctx.mv, ctx.av, ctx.t
    out: dict[str, float] = {}
    comp = av.comp
    w = mv.window_s
    d0 = max(mv.t_close - 60 - t, 0)
    elapsed = t - mv.t_open

    raw60, depth5 = _book_features(mv, out)
    _trade_features(mv, out)
    _spot_flow(av, mv, out)

    # ---- volatility
    s1m, s5m, s1h = sigma_spot_rel(comp, 60), sigma_spot_rel(comp, 300), sigma_spot_rel(comp, 3600)
    s30 = sigma_spot_rel(comp, 1800)
    out["vol_1m"], out["vol_5m"], out["vol_1h"] = s1m * 1e4, s5m * 1e4, s1h * 1e4
    out["vol_ratio"] = _div(s1m, s1h)
    jump = NAN
    if comp.shape[0] >= 61 and math.isfinite(s5m) and s5m > 0:
        with np.errstate(all="ignore"):
            r5 = np.diff(np.log(comp[-61:][::5]))
        r5 = r5[np.isfinite(r5)]
        if r5.shape[0]:
            jump = float(r5[int(np.argmax(np.abs(r5)))]) / (s5m * math.sqrt(5))
    out["vol_jump_signed"], out["vol_jump_abs"] = jump, abs(jump) if math.isfinite(jump) else NAN

    # ---- position in the window
    sig_idx = sigma_index(av, 1800)
    b_hat, a_last = raw_estimate(av)
    o = observed_open(av, mv.t_open)
    sd = sig_idx * math.sqrt(d0 + AVG_WINDOW_TERM) if math.isfinite(sig_idx) else NAN
    pos_z = _div(b_hat - o, sd)
    out["pos_z"], out["pos_z_index"] = pos_z, _div(a_last - o, sd)
    out["pos_frac"] = elapsed / w
    a_al = _aligned_index(av)
    seg = a_al[-elapsed:] if 0 < elapsed <= a_al.shape[0] else a_al[:0]
    seg = seg[np.isfinite(seg)] - o
    if seg.shape[0] and math.isfinite(o):
        sg = np.sign(seg)
        sg = sg[sg != 0]
        out["pos_crossings"] = float((sg[1:] != sg[:-1]).sum()) if sg.shape[0] > 1 else 0.0
        out["pos_maxmove_ratio"] = _div(float(np.abs(seg).max()), sd)
        out["pos_runup"] = _div(float(seg.max() + seg.min()), sig_idx * math.sqrt(elapsed + 1.0))
    else:
        out["pos_crossings"] = out["pos_maxmove_ratio"] = out["pos_runup"] = NAN

    # ---- lead-lag
    out["ll_raw_minus_index_z"] = _div(b_hat - a_last, sig_idx * math.sqrt(30.0))
    for hh in (5, 15, 60):
        out[f"ll_ret_{hh}s"] = _ret_z(comp, hh, s30)
    if ctx.btc is not None and mv.asset != "btc":
        bs30 = sigma_spot_rel(ctx.btc.comp, 1800)
        out["ll_btc_ret_15s"], out["ll_btc_ret_60s"] = _ret_z(ctx.btc.comp, 15, bs30), _ret_z(ctx.btc.comp, 60, bs30)
        bb, _ = raw_estimate(ctx.btc)
        bsig = sigma_index(ctx.btc, 1800)
        out["ll_btc_pos_z"] = _div(bb - observed_open(ctx.btc, mv.t_open), bsig * math.sqrt(d0 + AVG_WINDOW_TERM))
    else:
        out["ll_btc_ret_15s"] = out["ll_btc_ret_60s"] = out["ll_btc_pos_z"] = NAN

    # ---- time, classic indicators
    _time_features(t, out)
    _classic(av, out)

    # ---- derivatives (Kraken perpetual, 1-minute candles closed by t)
    out["dv_basis_dev"] = out["dv_perp_lead"] = NAN
    k = av.perp_t.shape[0]
    if k >= 20 and comp.shape[0] > 0 and t - int(av.perp_t[-1]) - 60 < 180:
        pos = comp.shape[0] - 1 - (t - (av.perp_t + 60))          # composite at each candle's close
        okm = (pos >= 0) & (pos < comp.shape[0])
        sel = np.flatnonzero(okm)[-61:]
        if sel.shape[0] >= 20:
            spot_at = comp[pos[sel].astype(int)]
            with np.errstate(all="ignore"):
                basis = av.perp_close[sel] / spot_at - 1.0
            fin = np.isfinite(basis)
            if fin[-1] and fin.sum() >= 20 and math.isfinite(s30) and s30 > 0:
                out["dv_basis_dev"] = float(basis[-1] - np.median(basis[fin])) / (s30 * math.sqrt(60))
                if fin[-2] and int(av.perp_t[sel[-1]] - av.perp_t[sel[-2]]) == 60:
                    out["dv_perp_lead"] = float(basis[-1] - basis[-2]) / (s30 * math.sqrt(60))

    # ---- scalping indicators (D53)
    _scalping(av, mv, out)

    # ---- higher timeframes
    for name, hh in (("htf_ret_5m", 300), ("htf_ret_15m", 900), ("htf_ret_1h", 3600), ("htf_ret_2h", 7200)):
        out[name] = _ret_z(comp, hh, s30)

    # ---- crowd drift: the Polymarket price's own path through the window (sampled every 5 s)
    _crowd(mv, out)

    # ---- streaks
    pr = mv.prior
    out["st_prev1"] = float(pr[-1]) if len(pr) >= 1 else NAN
    out["st_prev3"] = float(sum(pr[-3:])) if len(pr) >= 3 else NAN
    out["st_prev5"] = float(sum(pr[-5:])) if len(pr) >= 5 else NAN

    # ---- custom indicators
    q = mv.quote()
    mid = (q[0] + q[1]) / 2 if q else NAN
    p_model = float(ndtr(pos_z)) if math.isfinite(pos_z) else NAN
    out["cu_lag_score"] = p_model - mid
    closing = NAN
    if comp.shape[0] > 15 and math.isfinite(sd) and math.isfinite(b_hat):
        c15 = float(comp[-16])
        sd15 = sig_idx * math.sqrt(d0 + 15 + AVG_WINDOW_TERM)
        z15 = _div(b_hat - (float(comp[-1]) - c15) - o, sd15)
        m15 = mv.mid_at(15)
        if math.isfinite(z15) and math.isfinite(m15):
            closing = (p_model - mid) - (float(ndtr(z15)) - m15)
    out["cu_lag_closing"] = closing
    left = max(mv.t_close - t, 1)
    out["cu_pressure"] = _div(raw60, depth5) * math.sqrt(w / left) if math.isfinite(raw60) else NAN
    agree = NAN
    if av.ex_mid.shape[1] > 5:
        dlt = av.ex_mid[:, -1] - av.ex_mid[:, -6]
        dlt = dlt[np.isfinite(dlt)]
        if dlt.shape[0] >= 2:
            agree = float((dlt > 0).sum() - (dlt < 0).sum()) / dlt.shape[0]
    out["cu_xvenue_agree"] = agree
    z60 = out["ll_ret_60s"]
    exh = NAN
    if math.isfinite(z60) and av.buy.shape[0] >= 60:
        vr = float(np.nansum(av.buy[-30:]) + np.nansum(av.sell[-30:]))
        vp = float(np.nansum(av.buy[-60:-30]) + np.nansum(av.sell[-60:-30]))
        exh = -math.copysign(abs(z60) * max(0.0, 1.0 - vr / vp), z60) if abs(z60) >= 1.0 and vp > 0 else 0.0
    out["cu_exhaustion"] = exh
    gap = NAN
    sib_open = (observed_open(av, mv.t_close - HORIZON_S[mv.sib_horizon])
                if mv.sib_horizon in HORIZON_S else NAN)
    if (mv.sib_ts.shape[0] and math.isfinite(sib_open) and t - float(mv.sib_ts[-1]) <= 120
            and math.isfinite(sd) and sd > 0 and math.isfinite(mid) and math.isfinite(o)):
        sb, sa = float(mv.sib_bid[-1]), float(mv.sib_ask[-1])
        if 0.0 < sb < sa < 1.0:
            ps = min(max((sb + sa) / 2, 0.01), 0.99)
            mu = sib_open + float(ndtri(ps)) * sd
            gap = float(ndtr((mu - o) / sd)) - mid
    out["cu_sibling_gap"] = gap
    bnd = (t // 900) * 900
    lo_s, hi_s = bnd - 30, min(t - 1, bnd + 29)                 # rows stamped lo_s … hi_s (newest visible: t − 1)
    last = av.buy.shape[0] - 1
    i0, i1 = last - ((t - 1) - lo_s), last - ((t - 1) - hi_s)
    if i0 >= 0 and i1 >= i0:
        tb = float(np.nansum(av.buy[i0:i1 + 1]))
        tsell = float(np.nansum(av.sell[i0:i1 + 1]))
        out["cu_boundary_flow"] = (tb - tsell) / (tb + tsell) if tb + tsell > 0 else 0.0
    else:
        out["cu_boundary_flow"] = NAN
    return {k2: _fin(out.get(k2, NAN)) for k2 in NAMES}
