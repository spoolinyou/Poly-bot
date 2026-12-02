"""Runtime settings: versioned in the database, editable from the dashboard,
always validated against the hard bounds in ticklock.hard_rules.

Each save creates a new version (who, when, why, config hash) and is one-click
revertible. Every trade is tagged with the config hash in force.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ticklock import hard_rules

PresetName = Literal["conservative", "balanced", "aggressive", "custom"]

PRESETS: dict[str, dict[str, Decimal]] = {
    # risk per trade (fraction of balance) and Kelly fraction — Section 6
    "conservative": {"risk": Decimal("0.005"), "kelly": Decimal("0.125")},
    "balanced": {"risk": Decimal("0.01"), "kelly": Decimal("0.25")},
    "aggressive": {"risk": Decimal("0.02"), "kelly": Decimal("0.3333")},
}


class Thresholds(BaseModel):
    lean: float = Field(0.55, ge=0.5, le=0.9)
    called: float = Field(0.75, ge=0.55, le=0.99)
    called_exit: float = Field(0.70, ge=0.5, le=0.99)            # hysteresis
    locked_confidence: float = Field(0.97, ge=hard_rules.LOCKED_MIN_CONFIDENCE_FLOOR, le=0.9999)
    locked_sigma: float = Field(3.0, ge=hard_rules.LOCKED_MIN_SIGMA_FLOOR, le=10)
    min_edge: Decimal = Field(Decimal("0.02"), ge=hard_rules.MIN_EDGE_FLOOR, le=Decimal("0.20"))
    max_spread: Decimal = Field(Decimal("0.06"), ge=Decimal("0.01"), le=Decimal("0.30"))
    min_book_depth: Decimal = Field(Decimal("20"), ge=Decimal("1"), le=Decimal("100000"))
    vol_spike_ratio: float = Field(2.5, ge=1.2, le=10)
    chop_crossings: int = Field(4, ge=2, le=50)                   # PTB crossings in 5 min = chop
    calibration_shrink: float = Field(0.7, ge=0.0, le=1.0)        # weight on model vs market price
    called_size_fraction: float = Field(0.5, ge=0.0, le=1.0)      # CALLED entries use half of LOCKED size
    # Anti-flip (D62). Defaults keep the original behaviour: a call reverses as soon as the other side
    # reaches `called`, and a first call is made the second confidence reaches it.
    flip_confidence: float = Field(0.75, ge=0.55, le=0.99)         # bar to reverse a call (the higher of this and called)
    flip_hold_s: int = Field(0, ge=0, le=600)                      # the other side must hold that bar this long
    call_hold_s: int = Field(0, ge=0, le=600)                      # the first call must hold `called` this long

    @model_validator(mode="after")
    def _ordered(self) -> Thresholds:
        if not (self.lean < self.called <= self.locked_confidence):
            raise ValueError("thresholds must satisfy lean < called ≤ locked")
        if self.called_exit > self.called:
            raise ValueError("called_exit must be ≤ called")
        return self


class StrategyParams(BaseModel):
    """Tunable parameters of the candidate strategies (see ticklock.strategies)."""

    late_window_max_frac_left: float = Field(0.33, ge=0.05, le=1.0)
    feed_lag_min_lead: float = Field(0.05, ge=0.01, le=0.30)
    feed_lag_min_book_age_ms: int = Field(400, ge=0, le=5000)
    cross_window_min_gap: float = Field(0.03, ge=0.005, le=0.30)
    early_edge_max_frac_elapsed: float = Field(0.50, ge=0.05, le=1.0)
    early_edge_min_confidence: float = Field(0.65, ge=0.5, le=0.99)
    early_edge_min_edge: Decimal = Field(Decimal("0.04"), ge=hard_rules.MIN_EDGE_FLOOR, le=Decimal("0.30"))
    favorite_min_price: Decimal = Field(Decimal("0.85"), ge=Decimal("0.60"), le=Decimal("0.97"))


class Sizing(BaseModel):
    preset: PresetName = "conservative"
    custom_risk: Decimal = Field(Decimal("0.005"), gt=0, le=hard_rules.MAX_RISK_PER_TRADE)
    custom_kelly: Decimal = Field(Decimal("0.125"), gt=0, le=hard_rules.MAX_KELLY_FRACTION)

    def risk_fraction(self) -> Decimal:
        return self.custom_risk if self.preset == "custom" else PRESETS[self.preset]["risk"]

    def kelly_fraction(self) -> Decimal:
        return self.custom_kelly if self.preset == "custom" else PRESETS[self.preset]["kelly"]


class Limits(BaseModel):
    daily_loss: Decimal = Field(Decimal("0.03"), gt=0, le=hard_rules.DAILY_LOSS_LIMIT_MAX)
    weekly_loss: Decimal = Field(Decimal("0.06"), gt=0, le=hard_rules.WEEKLY_LOSS_LIMIT_MAX)
    max_drawdown: Decimal = Field(Decimal("0.10"), gt=0, le=hard_rules.MAX_DRAWDOWN_MAX)
    per_coin: Decimal = Field(hard_rules.MAX_EXPOSURE_PER_COIN, gt=0, le=hard_rules.MAX_EXPOSURE_PER_COIN)
    per_group: Decimal = Field(hard_rules.MAX_EXPOSURE_PER_GROUP, gt=0, le=hard_rules.MAX_EXPOSURE_PER_GROUP)
    total: Decimal = Field(hard_rules.MAX_EXPOSURE_TOTAL, gt=0, le=hard_rules.MAX_EXPOSURE_TOTAL)


class EntryCfg(BaseModel):
    """How the bot buys once a strategy wants in.

    take    — buy now at the ask with an immediate-or-cancel limit (original behaviour).
    patient — rest a limit buy at min(ask at the call − discount, price_cap, the edge-gated max
              price) and wait for the market to come to it; cancelled on a weaker or flipped call,
              a risk condition, a fast index move, timeout, or near the window's close.
    """
    mode: Literal["take", "patient"] = "take"
    discount: Decimal = Field(Decimal("0.03"), ge=Decimal("0"), le=Decimal("0.20"))
    price_cap: Decimal = Field(Decimal("0.99"), ge=Decimal("0.05"), le=Decimal("0.99"))
    max_wait_s: int = Field(180, ge=10, le=hard_rules.RESTING_MAX_WAIT_S)
    min_seconds_left: int = Field(30, ge=hard_rules.RESTING_MIN_SECONDS_LEFT, le=3600)
    paper_through_ticks: int = Field(1, ge=hard_rules.RESTING_MIN_THROUGH_TICKS, le=5)

    @model_validator(mode="after")
    def _grid(self) -> EntryCfg:
        for name in ("discount", "price_cap"):
            v = getattr(self, name)
            if v != v.quantize(Decimal("0.01")):
                raise ValueError(f"{name} must be in whole cents")
        return self


def _whole_cents(model: BaseModel, names: tuple[str, ...]) -> None:
    for name in names:
        v = getattr(model, name)
        if v != v.quantize(Decimal("0.01")):
            raise ValueError(f"{name} must be in whole cents")


Coin = Literal["btc", "eth", "sol", "xrp"]


def _all_coins() -> list[Coin]:
    return ["btc", "eth", "sol", "xrp"]


class SquawkStop(BaseModel):
    """SquawkBot exit settings. The threshold and dip modes each keep their own copy (D67)."""
    stop_enabled: bool = True
    stop_basis: Literal["offset", "absolute"] = "offset"
    stop_offset: Decimal = Field(Decimal("0.15"), ge=Decimal("0.01"), le=Decimal("0.98"))
    stop_price: Decimal = Field(Decimal("0.65"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    max_loss_per_share: Decimal = Field(Decimal("0.20"), ge=Decimal("0.01"), le=Decimal("0.98"))
    stop_confirm_ms: int = Field(1500, ge=hard_rules.STOP_CONFIRM_MIN_MS, le=60_000)
    stop_rest_until_s: int = Field(10, ge=hard_rules.EXIT_REST_MIN_SECONDS_LEFT, le=3600)
    take_profit_enabled: bool = False
    take_profit_price: Decimal = Field(Decimal("0.97"), ge=Decimal("0.02"), le=hard_rules.MAX_PRICE)

    @model_validator(mode="after")
    def _grid(self) -> SquawkStop:
        _whole_cents(self, ("stop_offset", "stop_price", "max_loss_per_share", "take_profit_price"))
        if self.stop_basis == "offset" and self.stop_offset >= self.max_loss_per_share:
            raise ValueError("stop_offset must be smaller than max_loss_per_share (the trigger sits above the floor)")
        return self


class SquawkProfile(BaseModel):
    """SquawkBot settings for one window length. Times are stored in seconds (shown as min:sec)."""
    enabled: bool = False
    coins: list[Coin] = Field(default_factory=_all_coins)
    cross_enabled: bool = True                 # threshold mode (squawk_cross)
    dip_enabled: bool = True                   # dip mode (squawk_dip)
    # threshold mode
    entry_min_price: Decimal = Field(Decimal("0.80"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    entry_max_price: Decimal = Field(Decimal("0.90"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    entry_max_seconds_left: int = Field(300, ge=hard_rules.SQUAWK_MIN_SECONDS_LEFT, le=86_400)
    min_seconds_left: int = Field(15, ge=hard_rules.SQUAWK_MIN_SECONDS_LEFT, le=3600)
    confirm_ms: int = Field(1500, ge=0, le=60_000)
    # dip mode
    touch_price: Decimal = Field(Decimal("0.80"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    touch_max_seconds_left: int = Field(300, ge=hard_rules.SQUAWK_MIN_SECONDS_LEFT, le=86_400)
    dip_price: Decimal = Field(Decimal("0.70"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    buy_max_seconds_left: int = Field(300, ge=hard_rules.SQUAWK_MIN_SECONDS_LEFT, le=86_400)
    dip_disarm_price: Decimal = Field(Decimal("0.60"), ge=hard_rules.MIN_PRICE, le=hard_rules.MAX_PRICE)
    arm_timeout_s: int = Field(0, ge=0, le=86_400)                 # 0 = off
    entry_order: Literal["take", "rest"] = "take"
    # exits (separate copies per mode)
    cross_stop: SquawkStop = Field(default_factory=SquawkStop)
    dip_stop: SquawkStop = Field(default_factory=SquawkStop)
    # filters and limits
    require_model_agree: bool = False
    max_entries_per_market: int = Field(1, ge=1, le=3)
    reenter_after_stop: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> SquawkProfile:
        _whole_cents(self, ("entry_min_price", "entry_max_price", "touch_price", "dip_price", "dip_disarm_price"))
        if self.entry_min_price > self.entry_max_price:
            raise ValueError("entry_min_price must be ≤ entry_max_price")
        if self.min_seconds_left > self.entry_max_seconds_left or self.min_seconds_left > self.buy_max_seconds_left:
            raise ValueError("min_seconds_left must be ≤ the entry and dip buy windows")
        if not (self.dip_disarm_price < self.dip_price <= self.touch_price):
            raise ValueError("dip mode needs disarm price < dip price ≤ touch price")
        return self


def _profile(window_s: int, enabled: bool) -> SquawkProfile:
    third = window_s // 3                      # 5m and 1h scale the time windows to a third of the window
    return SquawkProfile(enabled=enabled, entry_max_seconds_left=third, touch_max_seconds_left=third,
                         buy_max_seconds_left=third)


class SquawkParams(BaseModel):
    """SquawkBot (D67): per-window profiles plus sizing shared by both modes."""
    m5: SquawkProfile = Field(default_factory=lambda: _profile(300, False))
    m15: SquawkProfile = Field(default_factory=lambda: _profile(900, True))
    h1: SquawkProfile = Field(default_factory=lambda: _profile(3600, False))
    size_mode: Literal["fixed_usd", "pct_bankroll", "contracts"] = "fixed_usd"
    size_value: Decimal = Field(Decimal("5"), gt=0, le=Decimal("10000"))
    max_open_positions: int = Field(4, ge=1, le=20)

    @model_validator(mode="after")
    def _size(self) -> SquawkParams:
        if self.size_mode == "pct_bankroll" and self.size_value > hard_rules.MAX_RISK_PER_TRADE * 100:
            raise ValueError(f"size_value is a % of the bankroll here: at most {hard_rules.MAX_RISK_PER_TRADE * 100}%")
        return self

    def profile(self, horizon: str) -> SquawkProfile | None:
        return {"5m": self.m5, "15m": self.m15, "1h": self.h1}.get(horizon)


class MacroEvent(BaseModel):
    name: str
    at_utc: str                      # ISO time, e.g. "2026-12-09T19:00:00Z"
    before_min: int = Field(30, ge=0, le=240)
    after_min: int = Field(30, ge=0, le=240)


class RuntimeSettings(BaseModel):
    windows: list[str] = Field(default_factory=lambda: ["5m", "15m", "1h"])
    record_windows: list[str] = Field(default_factory=lambda: ["5m", "15m", "1h", "1d"])
    coins: Literal["all"] | list[str] = "all"
    thresholds: Thresholds = Field(default_factory=Thresholds)
    strategy_params: StrategyParams = Field(default_factory=StrategyParams)
    sizing: Sizing = Field(default_factory=Sizing)
    limits: Limits = Field(default_factory=Limits)
    auto_promote: bool = False
    entry: EntryCfg = Field(default_factory=EntryCfg)
    squawk: SquawkParams = Field(default_factory=SquawkParams)
    exit_policy: Literal["hold", "exit_if_better"] = "hold"
    exit_margin: Decimal = Field(Decimal("0.02"), ge=Decimal("0.005"), le=Decimal("0.2"))
    settlement_convention: Literal["[T-60,T)", "(T-60,T]"] = "[T-60,T)"
    spot_exchanges: list[str] = Field(default_factory=lambda: ["coinbase", "kraken", "bitstamp", "gemini",
                                                               "cryptocom", "binanceus"])
    macro_events: list[MacroEvent] = Field(default_factory=list)
    paid_plans_enabled: bool = False
    open_signup: bool = False
    ai_monthly_cap_usd: Decimal = Field(Decimal("20"), ge=0, le=Decimal("1000"))
    ai_model_routine: str = "claude-sonnet-5-5"
    ai_model_deep: str = "claude-opus-5-5"
    member_signal_delay_s: int = Field(300, ge=0, le=3600)        # Free plan delay
    kalshi_cross_venue: bool = False

    @field_validator("windows", "record_windows")
    @classmethod
    def _known_windows(cls, v: list[str]) -> list[str]:
        allowed = {"5m", "15m", "1h", "4h", "1d"}
        bad = [w for w in v if w not in allowed]
        if bad:
            raise ValueError(f"unknown windows {bad}")
        return v

    @field_validator("spot_exchanges")
    @classmethod
    def _known_exchanges(cls, v: list[str]) -> list[str]:
        allowed = {"coinbase", "kraken", "bitstamp", "gemini", "cryptocom", "binanceus"}
        bad = [e for e in v if e not in allowed]
        if bad:
            raise ValueError(f"exchange(s) {bad} aren't allowed (US-accessible constituents only)")
        return v

    def config_hash(self) -> str:
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()[:12]


def default_settings() -> RuntimeSettings:
    return RuntimeSettings()


def parse_settings(data: dict[str, Any] | None) -> RuntimeSettings:
    return RuntimeSettings.model_validate(data or {})
