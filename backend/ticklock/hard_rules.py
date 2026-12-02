"""Hard safety rules.

These constants are the outer walls of the system. The dashboard can't change
them: runtime settings are validated against these bounds, and the risk engine,
execution layer and venue client enforce them directly. Changing a value here
takes a code change, passing tests (tests/test_hard_rules.py) and a redeploy.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

# ---------------------------------------------------------------- orders
LIMIT_ORDERS_ONLY: Final = True              # market orders are never sent
MAX_SLIPPAGE_TICKS: Final = 2                # max price = reference price + 2 ticks (1 tick = $0.01)
MAX_DEPTH_FRACTION: Final = Decimal("0.20")  # take at most 20% of visible depth at acceptable prices
MAX_ORDERS_PER_MINUTE: Final = 30            # all markets together (venue limit is 25 requests/second)
MAX_ORDERS_PER_MARKET_PER_MINUTE: Final = 6
MIN_PRICE: Final = Decimal("0.01")           # venue price grid (verified: Crypto Schema)
MAX_PRICE: Final = Decimal("0.99")
ENTRY_JITTER_MS: Final = (50, 400)           # random delay before each entry

# ---------------------------------------------------------------- sizing caps (fractions of balance)
MAX_RISK_PER_TRADE: Final = Decimal("0.03")  # Custom preset slider hard cap: 3%
MAX_KELLY_FRACTION: Final = Decimal("0.5")
MAX_EXPOSURE_PER_COIN: Final = Decimal("0.05")
MAX_EXPOSURE_PER_GROUP: Final = Decimal("0.08")   # BTC, ETH, SOL (and XRP) count as one group
MAX_EXPOSURE_TOTAL: Final = Decimal("0.10")
CORRELATED_GROUPS: Final = {"majors": frozenset({"btc", "eth", "sol", "xrp"})}

# ---------------------------------------------------------------- breakers (fractions of balance)
DAILY_LOSS_LIMIT_MAX: Final = Decimal("0.03")     # settings may tighten, never loosen
WEEKLY_LOSS_LIMIT_MAX: Final = Decimal("0.06")
MAX_DRAWDOWN_MAX: Final = Decimal("0.10")
LOSING_STREAK_HALVE_SIZE: Final = 5

# ---------------------------------------------------------------- halts
FEED_STALE_SLACK_MS: Final = 500             # stale = no update within expected cadence + 500 ms
MAX_CLOCK_DRIFT_MS: Final = 100
API_ERROR_SPIKE: Final = (5, 60)             # 5 venue API errors within 60 s → halt
SPOOF_VANISH_MS: Final = 1500                # size that appears and vanishes this fast is ignored
SPOOF_RECENT_MS: Final = 60_000              # a flagged level counts as spoof-like (and is ignored) this long
FAST_MOVE_CANCEL_SIGMA: Final = 2.0          # cancel resting orders when the index moves > 2σ in 5 s
RESTING_MAX_WAIT_S: Final = 900              # a resting entry order never lives longer than 15 min
RESTING_MIN_SECONDS_LEFT: Final = 10         # …and is always gone ≥ 10 s before the window closes
RESTING_MIN_THROUGH_TICKS: Final = 1         # paper fills a resting buy only when the ask trades through it
HEARTBEAT_TIMEOUT_S: Final = 10              # dead-man switch: no heartbeat → cancel all open orders

# ---------------------------------------------------------------- exits before resolution (SquawkBot, D67–D70)
# Selling a held position early is UNVERIFIED on the venue (docs/market-mechanics.md, 2026-11-30): the docs
# disagree on how a NO position is closed, and an oversized sell may open a short. While this is False no
# sell intent passes the venue client, the live broker refuses exits, and no strategy that relies on
# exits can be promoted to (or run in) live. Lifting it takes a code change, a DECISION and tests.
LIVE_EXITS_ENABLED: Final = False
EXIT_INTENTS: Final = frozenset({"ORDER_INTENT_SELL_LONG", "ORDER_INTENT_SELL_SHORT"})
SQUAWK_MIN_SECONDS_LEFT: Final = 10          # a SquawkBot entry is never placed later than this before the close
STOP_CONFIRM_MIN_MS: Final = 500             # a stop needs its trigger to hold at least this long (anti stop-hunt)
EXIT_IOC_MAX_TICKS: Final = 2                # a stop's IOC sell is limited to ≥ price − 2 ticks (and ≥ the floor)
EXIT_REST_MIN_SECONDS_LEFT: Final = 10       # a resting floor sell is gone at least this long before the close

# ---------------------------------------------------------------- trade gate floors
MIN_EDGE_FLOOR: Final = Decimal("0.01")      # settings may raise the 2¢ default, never below 1¢
LOCKED_MIN_CONFIDENCE_FLOOR: Final = 0.90
LOCKED_MIN_SIGMA_FLOOR: Final = 2.0

# ---------------------------------------------------------------- venue allowlist
# The only hosts the venue client will ever sign requests for.
ALLOWED_SIGNED_HOSTS: Final = frozenset({"api.polymarket.us"})
ALLOWED_PUBLIC_HOSTS: Final = frozenset({"gateway.polymarket.us", "api.polymarket.us"})
# Endpoints the trading client may call with a signature. Anything else (withdrawals,
# transfers, account settings) is refused before a request is built.
ALLOWED_SIGNED_ENDPOINTS: Final = frozenset({
    ("GET", "/v1/account/balances"),
    ("GET", "/v1/portfolio/positions"),
    ("GET", "/v1/portfolio/activities"),
    ("GET", "/v1/orders/open"),
    ("GET", "/v1/order/{orderId}"),
    ("POST", "/v1/orders"),
    ("POST", "/v1/order/preview"),
    ("POST", "/v1/order/{orderId}/cancel"),
    ("POST", "/v1/orders/open/cancel"),
    ("GET", "/v1/incentives"),
    ("GET", "/v1/ws/markets"),
    ("GET", "/v1/ws/private"),
})

# ---------------------------------------------------------------- research gates
GATE_PAPER_MIN_TRADES: Final = 300
GATE_LIVE_MIN_PAPER_TRADES: Final = 200
GATE_LIVE_MIN_PAPER_DAYS: Final = 14
LIVE_RAMP_FRACTION: Final = Decimal("0.25")  # first 2 weeks live at 25% of target size
LIVE_RAMP_DAYS: Final = 14
