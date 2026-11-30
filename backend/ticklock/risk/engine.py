"""Risk engine: halts, exposure caps, breakers and the trade gate (Sections 6–7).

Pure, synchronous logic over a RiskState snapshot so every hard rule can be unit
tested in isolation (tests/test_hard_rules.py).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from ticklock import hard_rules
from ticklock.config_schema import Limits
from ticklock.feeds.base import FeedMonitor
from ticklock.venue.models import Book

# ---------------------------------------------------------------- halts


@dataclass
class SystemHealth:
    clock_drift_ms: float | None = None
    api_errors_recent: int = 0
    kill_switch: bool = False
    position_mismatch: str | None = None
    unexpected_fill: str | None = None
    engine_heartbeat_ok: bool = True


def halt_reasons(*, feeds: list[FeedMonitor], health: SystemHealth, at_ms: int,
                 rule_ok: bool, rule_reason: str = "", book: Book | None = None,
                 book_required: bool = True) -> list[str]:
    """Reasons to HALT a market. Empty list = no halt. (Hard rule: halts are in code.)"""
    out: list[str] = []
    if health.kill_switch:
        out.append("kill switch is on")
    for f in feeds:
        if f.required and f.is_stale(at_ms):
            age = f.age_ms(at_ms)
            out.append(f"{f.name} stale ({'no data' if age is None else f'{age / 1000:.1f}s old'})")
    if health.clock_drift_ms is not None and abs(health.clock_drift_ms) > hard_rules.MAX_CLOCK_DRIFT_MS:
        out.append(f"clock drift {health.clock_drift_ms:.0f} ms > {hard_rules.MAX_CLOCK_DRIFT_MS} ms")
    n, window = hard_rules.API_ERROR_SPIKE
    if health.api_errors_recent >= n:
        out.append(f"{health.api_errors_recent} venue API errors in {window}s")
    if health.position_mismatch:
        out.append(f"position mismatch with the venue: {health.position_mismatch}")
    if health.unexpected_fill:
        out.append(f"unexpected fill: {health.unexpected_fill}")
    if not health.engine_heartbeat_ok:
        out.append("engine heartbeat lost")
    if not rule_ok:
        out.append(f"resolution rule not recognized: {rule_reason}")
    if book is not None and book.crossed:
        out.append("crossed book")
    if book_required and book is not None and book.state and book.state not in ("MARKET_STATE_OPEN", ""):
        out.append(f"market state {book.state}")
    return out


def market_risk_reasons(*, th: Any, book: Book | None, stable_depth: Callable[[], Decimal], spike: float | None,
                        crossings_5m: int, trades_10s: int, macro: list[str]) -> list[str]:
    """Risk filters for one market (D29: they block trading, never the call). Shared by the Engine and the
    SquawkBot simulator so both block the same moments. `stable_depth` is only asked for when the raw book is
    deep enough (it walks the spoof filter's state)."""
    out: list[str] = []
    if spike is not None and spike >= th.vol_spike_ratio:
        out.append(f"volatility spike ({spike:.1f}× normal)")
    if book is not None:
        spread = book.spread
        if spread is None:
            out.append("one-sided book")
        elif spread > th.max_spread:
            out.append(f"wide spread ({spread * 100:.0f}¢)")
        depth = book.depth("bid", 5) + book.depth("ask", 5)
        if depth < th.min_book_depth:
            out.append(f"thin book ({depth:.0f} contracts)")
        else:
            # Hard rule: spoof-like size (appears and vanishes fast) is ignored. Trading is blocked when what is
            # left is too thin to trade against — not merely because levels flicker (DECISIONS D30).
            stable = stable_depth()
            if stable < th.min_book_depth:
                out.append(f"spoof-like liquidity (only {stable:.0f} stable contracts)")
    else:
        out.append("no order book yet")
    if crossings_5m >= th.chop_crossings:
        out.append(f"chop at the strike ({crossings_5m} crossings in 5 min)")
    if trades_10s >= 60:
        out.append(f"abnormal activity ({trades_10s} trades in 10 s)")
    out += [f"macro event: {name}" for name in macro]
    return out


def macro_active(events: list[Any], at_ms: int) -> list[str]:
    """Names of the macro events whose blackout window covers `at_ms` (settings.macro_events)."""
    from datetime import datetime as _dt
    out = []
    for ev in events:
        try:
            t = int(_dt.fromisoformat(ev.at_utc.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            continue
        if t - ev.before_min * 60_000 <= at_ms <= t + ev.after_min * 60_000:
            out.append(ev.name)
    return out


# ---------------------------------------------------------------- exposure


@dataclass
class Position:
    slug: str
    asset: str
    window_end_ms: int
    usd_at_risk: Decimal          # amount paid, not yet resolved


def exposure_check(positions: list[Position], *, asset: str, add_usd: Decimal, balance: Decimal,
                   limits: Limits) -> str | None:
    """Positions on the same coin with overlapping windows count as one exposure; correlated
    coins count as one group. Returns a reason when the new order would breach a cap."""
    if balance <= 0:
        return "balance unavailable"
    coin = sum((p.usd_at_risk for p in positions if p.asset == asset), Decimal(0)) + add_usd
    if coin > limits.per_coin * balance:
        return f"{asset.upper()} exposure would be {coin / balance:.1%} (cap {limits.per_coin:.0%})"
    for name, members in hard_rules.CORRELATED_GROUPS.items():
        if asset in members:
            grp = sum((p.usd_at_risk for p in positions if p.asset in members), Decimal(0)) + add_usd
            if grp > limits.per_group * balance:
                return f"{name} group exposure would be {grp / balance:.1%} (cap {limits.per_group:.0%})"
    total = sum((p.usd_at_risk for p in positions), Decimal(0)) + add_usd
    if total > limits.total * balance:
        return f"total exposure would be {total / balance:.1%} (cap {limits.total:.0%})"
    return None


# ---------------------------------------------------------------- breakers


@dataclass
class ClosedTrade:
    closed_at: datetime
    pnl: Decimal


@dataclass
class BreakerState:
    paused_until: datetime | None = None      # daily breaker (auto-clears next UTC day)
    weekly_latched: bool = False               # needs manual reset
    drawdown_latched: bool = False             # paper-only until manual reset
    size_multiplier: Decimal = Decimal(1)
    reasons: list[str] = field(default_factory=list)


def evaluate_breakers(trades: list[ClosedTrade], *, now: datetime, balance: Decimal, peak_balance: Decimal,
                      limits: Limits, latched_weekly: bool = False, latched_drawdown: bool = False) -> BreakerState:
    st = BreakerState(weekly_latched=latched_weekly, drawdown_latched=latched_drawdown)
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=day_start.weekday())
    day_pnl = sum((t.pnl for t in trades if t.closed_at >= day_start), Decimal(0))
    week_pnl = sum((t.pnl for t in trades if t.closed_at >= week_start), Decimal(0))
    base = balance - day_pnl if balance - day_pnl > 0 else balance   # start-of-day balance
    if day_pnl < 0 and -day_pnl >= limits.daily_loss * base:
        st.paused_until = day_start + timedelta(days=1)
        st.reasons.append(f"daily loss {(-day_pnl / base):.1%} ≥ {limits.daily_loss:.0%}: paused until next UTC day")
    wbase = balance - week_pnl if balance - week_pnl > 0 else balance
    if week_pnl < 0 and -week_pnl >= limits.weekly_loss * wbase:
        st.weekly_latched = True
    if st.weekly_latched:
        st.reasons.append(f"weekly loss limit {limits.weekly_loss:.0%} hit: paused until you reset")
    if peak_balance > 0 and (peak_balance - balance) >= limits.max_drawdown * peak_balance:
        st.drawdown_latched = True
    if st.drawdown_latched:
        st.reasons.append(f"drawdown past {limits.max_drawdown:.0%}: paper-only until you reset")
    # 5 losses in a row (today) halves size for the rest of the day
    today = sorted((t for t in trades if t.closed_at >= day_start), key=lambda t: t.closed_at)
    streak = 0
    for t in reversed(today):
        if t.pnl < 0:
            streak += 1
        else:
            break
    if streak >= hard_rules.LOSING_STREAK_HALVE_SIZE:
        st.size_multiplier = Decimal("0.5")
        st.reasons.append(f"{streak} losses in a row: size halved for the day")
    return st


def breakers_block(st: BreakerState, now: datetime, live: bool) -> str | None:
    if st.paused_until and now < st.paused_until:
        return st.reasons[0] if st.reasons else "daily loss breaker"
    if st.weekly_latched:
        return "weekly loss breaker latched"
    if live and st.drawdown_latched:
        return "max drawdown breaker: live trading switched to paper-only"
    return None


# ---------------------------------------------------------------- rate limits


@dataclass
class OrderRateLimiter:
    sent: list[tuple[int, str]] = field(default_factory=list)    # (ms, slug)

    def check(self, slug: str, at_ms: int) -> str | None:
        cutoff = at_ms - 60_000
        self.sent = [(t, s) for t, s in self.sent if t >= cutoff]
        if len(self.sent) >= hard_rules.MAX_ORDERS_PER_MINUTE:
            return f"order rate limit ({hard_rules.MAX_ORDERS_PER_MINUTE}/min) reached"
        if sum(1 for _, s in self.sent if s == slug) >= hard_rules.MAX_ORDERS_PER_MARKET_PER_MINUTE:
            return f"per-market order limit ({hard_rules.MAX_ORDERS_PER_MARKET_PER_MINUTE}/min) reached"
        return None

    def record(self, slug: str, at_ms: int) -> None:
        self.sent.append((at_ms, slug))


# ---------------------------------------------------------------- spoof filter


@dataclass
class SpoofFilter:
    """Ignore size that appears and vanishes within SPOOF_VANISH_MS.

    State is kept per market, so a book message costs O(levels of that market) however many
    markets have come and gone; the Engine calls forget(slug) when it drops a market. (A single
    flat dict scanned on every message grew with uptime and saturated the live Engine's CPU —
    docs/failures.md, 2026-11-09.)"""

    seen: dict[str, dict[tuple[str, Decimal], int]] = field(default_factory=dict)  # slug -> (side, price) -> first ms
    flagged: dict[str, dict[tuple[str, Decimal], int]] = field(default_factory=dict)  # slug -> (side, price) -> flagged ms

    def observe(self, book: Book, at_ms: int) -> None:
        top = {("bid", lv.price) for lv in book.bids[:5]} | {("ask", lv.price) for lv in book.asks[:5]}
        # A level pushed down the book by better prices has not vanished: it is still there. Only a
        # level gone from the best 10 counts as gone (live data 2026-11-12: every better quote used
        # to evict the 5th level, re-age it and often flag it, so re-quoted books looked spoofed).
        near = top | {("bid", lv.price) for lv in book.bids[5:10]} | {("ask", lv.price) for lv in book.asks[5:10]}
        seen = self.seen.setdefault(book.slug, {})
        for key in [k for k in seen if k not in near]:
            if at_ms - seen[key] < hard_rules.SPOOF_VANISH_MS:
                self.flagged.setdefault(book.slug, {})[key] = at_ms
            del seen[key]
        for key in top:
            seen.setdefault(key, at_ms)
        flagged = self.flagged.get(book.slug)
        if flagged:           # "recent" means within SPOOF_RECENT_MS; older flags expire
            for key in [k for k, t in flagged.items() if at_ms - t > hard_rules.SPOOF_RECENT_MS]:
                del flagged[key]

    def recently_spoofed(self, slug: str, at_ms: int) -> int:
        return sum(1 for t in self.flagged.get(slug, {}).values() if at_ms - t <= hard_rules.SPOOF_RECENT_MS)

    def aged(self, book: Book, at_ms: int, min_age_ms: int = hard_rules.SPOOF_VANISH_MS) -> Book:
        """The book with liquidity younger than min_age_ms removed (sizing ignores it)."""
        seen = self.seen.get(book.slug, {})
        flagged = {k for k, t in self.flagged.get(book.slug, {}).items() if at_ms - t <= hard_rules.SPOOF_RECENT_MS}

        def keep(side: str, levels: list) -> list:  # type: ignore[type-arg]
            out = []
            for lv in levels:
                first = seen.get((side, lv.price))
                if first is not None and at_ms - first >= min_age_ms and (side, lv.price) not in flagged:
                    out.append(lv)
            return out
        return Book(book.slug, keep("bid", book.bids), keep("ask", book.asks), book.state,
                    book.exchange_ms, book.local_ms, book.last_trade)

    def stable_depth(self, book: Book, at_ms: int, levels: int = 5) -> Decimal:
        """Contracts within the best `levels` per side once spoof-like size is ignored: what a trade
        can actually count on. The Engine blocks trading when this is below the minimum depth."""
        aged = self.aged(book, at_ms)
        return aged.depth("bid", levels) + aged.depth("ask", levels)

    def clear(self, slug: str) -> None:
        self.flagged.pop(slug, None)

    def forget(self, slug: str) -> None:
        """Drop everything about a market the Engine no longer tracks."""
        self.seen.pop(slug, None)
        self.flagged.pop(slug, None)

    def size(self) -> int:
        return sum(len(v) for v in self.seen.values()) + sum(len(v) for v in self.flagged.values())
