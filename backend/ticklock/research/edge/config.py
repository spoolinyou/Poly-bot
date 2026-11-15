"""Constants of the edge research job. Changing a feature definition means bumping FEATURE_VERSION
(the per-day dataset cache is keyed by it)."""

from __future__ import annotations

FEATURE_VERSION = "4"

CHECKPOINTS: tuple[float, ...] = (0.05, 0.10, 0.25, 0.50)     # fraction of the window elapsed
LAGS: tuple[int, ...] = (0, 5, 15, 60)                         # seconds: features as of t − lag (decay test)
HORIZON_S: dict[str, int] = {"5m": 300, "15m": 900, "1h": 3600}
ASSETS: tuple[str, ...] = ("btc", "eth", "sol", "xrp")
EXCHANGES: tuple[str, ...] = ("coinbase", "kraken", "bitstamp", "gemini", "cryptocom", "binanceus")

LOOKBACK_S = 3 * 3600                 # history a feature may use
BOOK_PRE_S = 90                       # book snapshots loaded from this long before the open
AVG_WINDOW_TERM = (59 * 60 * 119) / 6 / 3600    # variance of a 60 s average, see model/fairvalue.py

# Venue fee schedule, docs.polymarket.us/fees, effective 2026-11-11: taker Θ by trailing 30-day
# taker volume. The research prices every call at Tier 1 (what a small account pays) and shows
# Tier 4 beside it. UNVERIFIED which tier the owner's account is on: the account API would say.
THETA_TIER1 = 0.095
THETA_TIER4 = 0.0695
SLIPPAGE = 0.01                       # per contract, added to the price paid

# Time split (by window end): oldest → newest. A gap of one hour (the longest window) is left
# between slices so no market straddles two of them.
TRAIN_FRAC, VALID_FRAC = 0.55, 0.15   # the newest 30% is the untouched final slice
SPLIT_GAP_S = 3600

RULE_BARS: tuple[float, ...] = (0.60, 0.65, 0.70, 0.75, 0.80)
RULE_MAX_PRICE: tuple[float | None, ...] = (0.55, 0.65, 0.75, None)
RULE_LATEST: tuple[float, ...] = (0.10, 0.25, 0.50)
RULE_SKIPS: tuple[str, ...] = ("none", "chop", "vol_spike", "thin_book", "all")

GATE_MIN_TRADES = 300
FDR_Q = 0.10
DSR_MIN = 0.95

# How much history a slow feature needs before its result means anything.
NEEDS_DAYS: dict[str, int] = {"tm_hour_sin": 28, "tm_hour_cos": 28, "tm_dow_weekend": 56, "tm_us_session": 28,
                              "tm_us_open_30m": 28, "tm_us_close_30m": 28}
