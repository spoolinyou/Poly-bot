"""Database schema (PostgreSQL 16 + TimescaleDB).

High-volume market data tables are Timescale hypertables (see the migration).
Everything else is ordinary relational state. Timestamps are timestamptz (UTC);
`*_ms` columns hold integer epoch milliseconds where exact ordering matters.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PRICE = Numeric(20, 8)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


def _now() -> Any:
    return func.now()


# ============================================================== market data (hypertables)


class IndexTick(Base):
    """The venue's 1-second settlement statistic (rolling 60 s RTI average) per asset."""

    __tablename__ = "index_ticks"
    asset: Mapped[str] = mapped_column(String(16), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    value: Mapped[Decimal] = mapped_column(PRICE)
    tick_count: Mapped[int] = mapped_column(SmallInteger)
    received_ms: Mapped[int] = mapped_column(BigInteger)


class BookSnapshot(Base):
    __tablename__ = "book_snapshots"
    slug: Mapped[str] = mapped_column(String(96), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)  # local receive
    exchange_ms: Mapped[int | None] = mapped_column(BigInteger)
    best_bid: Mapped[Decimal | None] = mapped_column(PRICE)
    best_ask: Mapped[Decimal | None] = mapped_column(PRICE)
    bid_depth: Mapped[Decimal | None] = mapped_column(PRICE)
    ask_depth: Mapped[Decimal | None] = mapped_column(PRICE)
    bids: Mapped[list[Any]] = mapped_column(JSONB)          # [[price, qty], ...] top 10
    asks: Mapped[list[Any]] = mapped_column(JSONB)
    state: Mapped[str | None] = mapped_column(String(48))


class VenueTrade(Base):
    __tablename__ = "venue_trades"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    slug: Mapped[str] = mapped_column(String(96), index=True)
    exchange_ms: Mapped[int | None] = mapped_column(BigInteger)
    price: Mapped[Decimal] = mapped_column(PRICE)
    qty: Mapped[Decimal] = mapped_column(PRICE)
    taker_side: Mapped[str | None] = mapped_column(String(24))


class SpotTick(Base):
    """Top of book from spot exchanges, sampled once per second per symbol."""

    __tablename__ = "spot_ticks"
    exchange: Mapped[str] = mapped_column(String(24), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    bid: Mapped[Decimal | None] = mapped_column(PRICE)
    ask: Mapped[Decimal | None] = mapped_column(PRICE)
    last: Mapped[Decimal | None] = mapped_column(PRICE)
    buy_vol: Mapped[Decimal | None] = mapped_column(PRICE)    # taker-buy volume in the second
    sell_vol: Mapped[Decimal | None] = mapped_column(PRICE)
    exchange_ms: Mapped[int | None] = mapped_column(BigInteger)
    received_ms: Mapped[int] = mapped_column(BigInteger)


class PricePoint(Base):
    """Venue price history (~1-minute points) backfilled for settled markets."""

    __tablename__ = "price_points"
    slug: Mapped[str] = mapped_column(String(96), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    long_price: Mapped[Decimal | None] = mapped_column(PRICE)     # cost to buy YES (Up)
    short_price: Mapped[Decimal | None] = mapped_column(PRICE)    # cost to buy NO (Down)


class IndexMinute(Base):
    """The venue's settlement statistic at 1-minute resolution (backfill beyond our 1 s recording)."""

    __tablename__ = "index_minutes"
    asset: Mapped[str] = mapped_column(String(16), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    close: Mapped[Decimal] = mapped_column(PRICE)


class FeedHealth(Base):
    __tablename__ = "feed_health"
    feed: Mapped[str] = mapped_column(String(48), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    latency_ms: Mapped[float | None] = mapped_column(Numeric(12, 2))
    age_ms: Mapped[float | None] = mapped_column(Numeric(12, 2))
    msgs: Mapped[int] = mapped_column(Integer, default=0)
    gaps: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16))           # ok | stale | down


# ============================================================== reference data


class Market(Base):
    __tablename__ = "markets"
    slug: Mapped[str] = mapped_column(String(96), primary_key=True)
    market_id: Mapped[str] = mapped_column(String(32))
    asset: Mapped[str] = mapped_column(String(16), index=True)
    horizon: Mapped[str] = mapped_column(String(8), index=True)
    index_symbol: Mapped[str] = mapped_column(String(24))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    price_to_beat: Mapped[Decimal | None] = mapped_column(PRICE)
    settlement_price: Mapped[Decimal | None] = mapped_column(PRICE)
    price_decimals: Mapped[int] = mapped_column(SmallInteger)
    fee_coefficient: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    tick_size: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    min_qty: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    rule_status: Mapped[str] = mapped_column(String(16))
    rule_template_id: Mapped[str] = mapped_column(String(32))
    rule_reason: Mapped[str] = mapped_column(Text, default="")
    rules_text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str | None] = mapped_column(String(8))
    convention_check: Mapped[str | None] = mapped_column(String(16))   # match | mismatch | n/a
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())


# ============================================================== signals, orders, trades


class SignalEvent(Base):
    """Every call-state change, with the inputs that caused it."""

    __tablename__ = "signal_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    slug: Mapped[str] = mapped_column(String(96), index=True)
    state: Mapped[str] = mapped_column(String(24))
    prev_state: Mapped[str | None] = mapped_column(String(24))
    side: Mapped[str | None] = mapped_column(String(8))           # UP | DOWN
    confidence: Mapped[float | None] = mapped_column(Numeric(8, 5))
    edge: Mapped[float | None] = mapped_column(Numeric(8, 5))
    fair_up: Mapped[float | None] = mapped_column(Numeric(8, 5))
    market_price: Mapped[float | None] = mapped_column(Numeric(8, 5))
    suggested_usd: Mapped[float | None] = mapped_column(Numeric(14, 2))
    reason: Mapped[str] = mapped_column(Text, default="")
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    trace_id: Mapped[str] = mapped_column(String(32), index=True)


class CallRecord(Base):
    """One row per settled market: each type of call (checkpoint reads, first LEAN/CALLED,
    LOCKED, final), its side, confidence, timing and price, and whether it was right.
    See ticklock.signals.ledger."""

    __tablename__ = "call_records"
    slug: Mapped[str] = mapped_column(String(96), primary_key=True)
    asset: Mapped[str] = mapped_column(String(16), index=True)
    horizon: Mapped[str] = mapped_column(String(8), index=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    outcome: Mapped[str | None] = mapped_column(String(8))            # UP | DOWN | None (void)
    result: Mapped[str] = mapped_column(String(8))                    # WIN | LOSS | VOID (final call)
    final_side: Mapped[str | None] = mapped_column(String(8))
    final_state: Mapped[str] = mapped_column(String(24))
    observed_from: Mapped[float | None] = mapped_column(Numeric(6, 4))  # window fraction first seen
    flips: Mapped[int] = mapped_column(SmallInteger, default=0)
    reads: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source: Mapped[str] = mapped_column(String(8), index=True)        # live | history
    traded_window: Mapped[bool] = mapped_column(Boolean, default=False)  # horizon was in the bot's windows
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


class BacktestJob(Base):
    """A quick backtest asked for from the dashboard; the research container runs it."""

    __tablename__ = "backtest_jobs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    created_by: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(80), default="")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)   # settings, days, horizons
    status: Mapped[str] = mapped_column(String(12), default="queued")     # queued | running | done | failed
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)   # local id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())
    mode: Mapped[str] = mapped_column(String(8), index=True)          # paper | live
    slug: Mapped[str] = mapped_column(String(96), index=True)
    side: Mapped[str] = mapped_column(String(8))                      # UP | DOWN
    intent: Mapped[str] = mapped_column(String(32))
    limit_price: Mapped[Decimal] = mapped_column(PRICE)               # YES terms
    qty: Mapped[Decimal] = mapped_column(PRICE)
    filled_qty: Mapped[Decimal] = mapped_column(PRICE, default=0)
    avg_price: Mapped[Decimal | None] = mapped_column(PRICE)
    fee: Mapped[Decimal] = mapped_column(PRICE, default=0)
    tif: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24))
    venue_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    strategy_id: Mapped[str] = mapped_column(String(48))
    strategy_version: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(16))
    trace_id: Mapped[str] = mapped_column(String(32), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")


class Fill(Base):
    __tablename__ = "fills"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    mode: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(PRICE)                     # price paid per contract on our side
    qty: Mapped[Decimal] = mapped_column(PRICE)
    fee: Mapped[Decimal] = mapped_column(PRICE)
    liquidity: Mapped[str] = mapped_column(String(8))                  # taker | maker
    venue_execution_id: Mapped[str | None] = mapped_column(String(64))


class BotTrade(Base):
    """One position from entry to resolution. Losing trades are never deleted."""

    __tablename__ = "bot_trades"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), index=True)
    slug: Mapped[str] = mapped_column(String(96), index=True)
    asset: Mapped[str] = mapped_column(String(16))
    horizon: Mapped[str] = mapped_column(String(8))
    side: Mapped[str] = mapped_column(String(8))
    qty: Mapped[Decimal] = mapped_column(PRICE)
    avg_cost: Mapped[Decimal] = mapped_column(PRICE)                   # per contract, ex fees
    fees: Mapped[Decimal] = mapped_column(PRICE)
    slippage: Mapped[Decimal] = mapped_column(PRICE, default=0)        # vs quote at decision time, total $
    state_at_entry: Mapped[str] = mapped_column(String(24))
    confidence_at_entry: Mapped[float] = mapped_column(Numeric(8, 5))
    edge_at_entry: Mapped[float] = mapped_column(Numeric(8, 5))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_reason: Mapped[str | None] = mapped_column(String(32))        # RESOLVED | FLIPPED | STOP | MANUAL
    outcome: Mapped[str | None] = mapped_column(String(8))             # WIN | LOSS | VOID
    pnl: Mapped[Decimal | None] = mapped_column(PRICE)
    strategy_id: Mapped[str] = mapped_column(String(48), index=True)
    strategy_version: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(16))
    trace_id: Mapped[str] = mapped_column(String(32), index=True)
    hour_utc: Mapped[int] = mapped_column(SmallInteger)
    exit_price: Mapped[Decimal | None] = mapped_column(PRICE)
    held_pnl: Mapped[Decimal | None] = mapped_column(PRICE)              # the same position held to resolution
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)       # SquawkBot: mode, stop settings, exit state


class SquawkTrigger(Base):
    """A SquawkBot trigger a halt or risk filter blocked, or a dip arming that never filled — graded at
    settlement (D29, D39/D46)."""

    __tablename__ = "squawk_triggers"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    strategy_id: Mapped[str] = mapped_column(String(48), index=True)
    slug: Mapped[str] = mapped_column(String(96), index=True)
    asset: Mapped[str] = mapped_column(String(16))
    horizon: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(24))                      # blocked | armed_unfilled
    side: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal | None] = mapped_column(PRICE)
    seconds_left: Mapped[Decimal | None] = mapped_column(Numeric(10, 1))
    reason: Mapped[str] = mapped_column(Text, default="")
    config_hash: Mapped[str] = mapped_column(String(16), default="")
    outcome: Mapped[str | None] = mapped_column(String(8))
    win: Mapped[bool | None] = mapped_column(Boolean)
    ev_contract: Mapped[Decimal | None] = mapped_column(PRICE)


class Strategy(Base):
    __tablename__ = "strategies"
    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    name: Mapped[str] = mapped_column(String(96))
    version: Mapped[int] = mapped_column(Integer, default=1)
    description: Mapped[str] = mapped_column(Text, default="")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="research")  # research|paper|eligible|live|retired
    status_reason: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    gate_report: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    paper_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    live_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())


class ResearchRun(Base):
    __tablename__ = "research_runs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="running")
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


# ============================================================== settings, control, logs


class SettingsVersion(Base):
    __tablename__ = "settings_versions"
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    created_by: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    config_hash: Mapped[str] = mapped_column(String(16))
    reverted_from: Mapped[int | None] = mapped_column(Integer)


class ControlState(Base):
    """Live switch, kill switch, breaker latches. Every change is also an event."""

    __tablename__ = "control_state"
    key: Mapped[str] = mapped_column(String(48), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())


class Event(Base):
    """Structured log: plain English in the UI, structured here."""

    __tablename__ = "events"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)          # time-sortable id
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    category: Mapped[str] = mapped_column(String(12), index=True)          # TRADE ORDER SIGNAL RISK FEED AUTH USER CHAT ADMIN DEPLOY SYSTEM
    severity: Mapped[str] = mapped_column(String(10), index=True)          # INFO WARN ERROR CRITICAL
    label: Mapped[str] = mapped_column(String(8))                          # RECORD | FAULT
    actor: Mapped[str] = mapped_column(String(64), index=True)             # bot | user:<id> | admin:<id> | system
    summary: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    code_location: Mapped[str] = mapped_column(String(160), default="")   # file:line
    commit: Mapped[str] = mapped_column(String(40), default="")
    trace_id: Mapped[str | None] = mapped_column(String(32), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    fix: Mapped[str] = mapped_column(Text, default="")
    next_actions: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    ai_analysis: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    audience: Mapped[str] = mapped_column(String(16), default="admins")   # admins | all | user:<id>
    kind: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(300), default="")
    event_id: Mapped[str | None] = mapped_column(String(26))


class NotificationRead(Base):
    __tablename__ = "notification_reads"
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class UserPref(Base):
    """Per-account UI preferences (e.g. the My board layout), so they follow the user across devices."""
    __tablename__ = "user_prefs"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())


class AiUsage(Base):
    __tablename__ = "ai_usage"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    model: Mapped[str] = mapped_column(String(48))
    purpose: Mapped[str] = mapped_column(String(48))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    user_id: Mapped[int | None] = mapped_column(Integer)
    event_id: Mapped[str | None] = mapped_column(String(26))


# ============================================================== users and auth


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)          # stored lower-case
    display_name: Mapped[str] = mapped_column(String(40))
    password_hash: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(12), default="member")      # owner admin moderator member
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_secret_enc: Mapped[str | None] = mapped_column(String(300))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)        # replay protection
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan: Mapped[str] = mapped_column(String(16), default="free")
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64))
    muted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    banned: Mapped[bool] = mapped_column(Boolean, default=False)
    staff_badge: Mapped[bool] = mapped_column(Boolean, default=False)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    mfa_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")


class WebAuthnCredential(Base):
    __tablename__ = "webauthn_credentials"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    credential_id: Mapped[str] = mapped_column(String(512), unique=True)   # base64url
    public_key: Mapped[str] = mapped_column(Text)                          # base64url COSE key
    sign_count: Mapped[int] = mapped_column(BigInteger, default=0)
    transports: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    name: Mapped[str] = mapped_column(String(60), default="Passkey")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hint: Mapped[str] = mapped_column(String(8))                            # last 4 chars, for display
    role: Mapped[str] = mapped_column(String(12), default="member")
    max_uses: Mapped[int] = mapped_column(Integer, default=1)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(String(80), default="", server_default="")


class OneTimeToken(Base):
    """Owner setup codes, email verification and password reset tokens (hashed)."""

    __tablename__ = "one_time_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(24))                        # owner_setup | verify | reset
    email: Mapped[str] = mapped_column(String(254))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


# ============================================================== chat


class ChatChannel(Base):
    __tablename__ = "chat_channels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(48))
    topic: Mapped[str] = mapped_column(String(200), default="")
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)         # only staff/bot can post
    slow_mode_s: Mapped[int] = mapped_column(Integer, default=0)
    min_plan: Mapped[str] = mapped_column(String(16), default="free")
    position: Mapped[int] = mapped_column(Integer, default=0)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("chat_channels.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)   # None = TickLock bot
    body: Mapped[str] = mapped_column(Text)
    reply_to: Mapped[int | None] = mapped_column(BigInteger)
    image_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_by: Mapped[int | None] = mapped_column(Integer)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    flags: Mapped[list[Any]] = mapped_column(JSONB, default=list)           # e.g. ["link_flagged"]
    mentions: Mapped[list[Any]] = mapped_column(JSONB, default=list)


class ChatReaction(Base):
    __tablename__ = "chat_reactions"
    message_id: Mapped[int] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    emoji: Mapped[str] = mapped_column(String(16), primary_key=True)


class ChatReport(Base):
    __tablename__ = "chat_reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"), index=True)
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    resolved_by: Mapped[int | None] = mapped_column(Integer)
    resolution: Mapped[str | None] = mapped_column(String(32))


class ModAction(Base):
    __tablename__ = "mod_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(24))      # mute unmute kick ban unban delete pin unpin slowmode filter
    target_user_id: Mapped[int | None] = mapped_column(Integer)
    target_message_id: Mapped[int | None] = mapped_column(BigInteger)
    channel_id: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(300), default="")
    duration_s: Mapped[int | None] = mapped_column(Integer)


class ChatFilter(Base):
    __tablename__ = "chat_filters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(8))         # word | link
    pattern: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(8), default="block")   # block | flag
    created_by: Mapped[int] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("kind", "pattern"),)


class Upload(Base):
    __tablename__ = "uploads"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    mime: Mapped[str] = mapped_column(String(32))
    size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


# ============================================================== payments (off by default)


class Plan(Base):
    __tablename__ = "plans"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)          # free | pro
    name: Mapped[str] = mapped_column(String(40))
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    interval: Mapped[str] = mapped_column(String(8), default="month")
    trial_days: Mapped[int] = mapped_column(Integer, default=0)
    features: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    signal_delay_s: Mapped[int] = mapped_column(Integer, default=0)
    stripe_price_id: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("plans.id"))
    status: Mapped[str] = mapped_column(String(24))     # trialing active past_due canceled
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now(), onupdate=_now())


class Coupon(Base):
    __tablename__ = "coupons"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    percent_off: Mapped[int] = mapped_column(Integer)
    max_redemptions: Mapped[int] = mapped_column(Integer, default=100)
    redemptions: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stripe_coupon_id: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class StripeEvent(Base):
    """Webhook idempotency: each Stripe event id is processed once."""

    __tablename__ = "stripe_events"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    type: Mapped[str] = mapped_column(String(80))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


Index("ix_events_cat_ts", Event.category, Event.ts.desc())
Index("ix_bot_trades_mode_closed", BotTrade.mode, BotTrade.closed_at)
