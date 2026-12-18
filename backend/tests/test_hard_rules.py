"""One test per hard safety rule (CLAUDE.md § Hard safety rules): each proves the rule blocks.

These are pure unit tests (no network, no database). The API-level rules — 2FA re-confirmation,
member can't reach admin, kill-switch replay protection, settings bounds through the API — are
covered again end to end in tests/api/test_api.py.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from ticklock import hard_rules
from ticklock.config_schema import Limits, RuntimeSettings
from ticklock.feeds.base import FeedMonitor
from ticklock.redact import contains_secret, redact_text
from ticklock.risk.engine import (
    ClosedTrade,
    OrderRateLimiter,
    Position,
    SpoofFilter,
    SystemHealth,
    breakers_block,
    evaluate_breakers,
    exposure_check,
    halt_reasons,
)
from ticklock.risk.sizing import size_trade
from ticklock.signals.engine import Conditions, MarketCall, State, evaluate
from ticklock.venue.auth import VenueSigner
from ticklock.venue.client import OrderRefused, OrderRequest, VenueClient, VenueError, validate_order
from ticklock.venue.models import Book, Level

NOW = 1_800_000_000_000
TEST_KEY = "nWGxne/9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A="       # RFC 8032 test vector 1 secret (public test data)


def book(bids: list[tuple[str, str]], asks: list[tuple[str, str]], slug: str = "btc-test") -> Book:
    return Book(slug, [Level(Decimal(p), Decimal(q)) for p, q in bids], [Level(Decimal(p), Decimal(q)) for p, q in asks],
                "MARKET_STATE_OPEN", NOW, NOW)


def order(**kw: Any) -> OrderRequest:
    base: dict[str, Any] = {"market_slug": "btc-test", "intent": "ORDER_INTENT_BUY_LONG", "price": Decimal("0.55"),
                            "quantity": Decimal("10")}
    return OrderRequest(**(base | kw))


# ---------------------------------------------------------------- keys, funds, signing
def test_venue_client_has_no_withdraw_transfer_or_account_settings_calls() -> None:
    names = {n.lower() for n, _ in inspect.getmembers(VenueClient, inspect.isfunction)}
    for bad in ("withdraw", "transfer", "deposit", "settings", "approve", "wallet"):
        assert not any(bad in n for n in names), f"VenueClient exposes a {bad} call"


def test_signed_requests_only_to_allowlisted_endpoints() -> None:
    assert hard_rules.ALLOWED_SIGNED_HOSTS == frozenset({"api.polymarket.us"})
    for method, path in hard_rules.ALLOWED_SIGNED_ENDPOINTS:
        assert "withdraw" not in path and "transfer" not in path, (method, path)

    async def call() -> None:
        c = VenueClient(signer=VenueSigner("key-id", TEST_KEY), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        await c._request("POST", "/v1/account/withdrawals", signed=True)

    import asyncio
    with pytest.raises(VenueError, match="not an allowlisted signed endpoint"):
        asyncio.run(call())


def test_venue_client_refuses_unknown_hosts() -> None:
    with pytest.raises(ValueError, match="allowlisted"):
        VenueClient(gateway_base="https://gateway.polymarket.us.evil.example")
    with pytest.raises(ValueError, match="allowlisted"):
        VenueClient(api_base="https://api.polymarket.example")


def test_fixtures_mode_never_signs_even_with_keys_present() -> None:
    import asyncio

    from ticklock.settings import Settings
    from ticklock.venue.client import make_client
    s = Settings(VENUE_MODE="fixtures", POLYMARKET_KEY_ID="key-id", POLYMARKET_SECRET_KEY=TEST_KEY)
    assert not s.has_venue_keys
    c = make_client(s, VenueSigner("key-id", TEST_KEY))
    assert not c.has_keys
    c.enable_trading(True)
    assert not c.trading_enabled
    with pytest.raises(VenueError, match="no API key"):
        asyncio.run(c.preview_order(order()))
    with pytest.raises(OrderRefused):
        asyncio.run(c.create_order(order()))


def test_signer_refuses_query_strings() -> None:
    with pytest.raises(ValueError):
        VenueSigner("key-id", TEST_KEY).headers("GET", "/v1/orders/open?limit=5")


def test_signer_never_shows_the_secret() -> None:
    s = VenueSigner("key-id", TEST_KEY)
    assert TEST_KEY not in repr(s) and TEST_KEY not in str(s)


# ---------------------------------------------------------------- orders
def test_orders_are_limit_orders_with_a_max_price() -> None:
    b = order().body()
    assert b["type"] == "ORDER_TYPE_LIMIT" and b["price"]["value"] == "0.55"
    assert "MARKET" not in str(b["type"])


@pytest.mark.parametrize("kw", [{"price": Decimal("0")}, {"price": Decimal("1.00")}, {"price": Decimal("0.555")},
                                {"quantity": Decimal("0")}, {"intent": "ORDER_INTENT_WITHDRAW"},
                                {"tif": "TIME_IN_FORCE_MARKET"}])
def test_invalid_orders_are_refused_before_any_network_call(kw: dict[str, Any]) -> None:
    with pytest.raises(OrderRefused):
        validate_order(order(**kw))


def test_preview_wraps_the_order_and_create_sends_it_flat() -> None:
    """Venue docs (2026-11-03): POST /v1/order/preview takes {"request": order}; POST /v1/orders is flat.
    The live probe got HTTP 400 "Request is required" while preview sent the flat body."""
    import asyncio
    import json as _json
    sent: list[httpx.Request] = []
    c = VenueClient(signer=VenueSigner("key-id", TEST_KEY),
                    transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json={})))
    asyncio.run(c.preview_order(order()))
    c.enable_trading(True)
    asyncio.run(c.create_order(order()))
    preview, create = (_json.loads(r.content) for r in sent)
    assert sent[0].url.path == "/v1/order/preview" and set(preview) == {"request"}
    assert preview["request"] == order().body()
    assert sent[1].url.path == "/v1/orders" and create == order().body()


def test_order_entry_disabled_until_the_live_broker_enables_it() -> None:
    import asyncio
    sent: list[httpx.Request] = []
    c = VenueClient(signer=VenueSigner("key-id", TEST_KEY), transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200)))
    with pytest.raises(OrderRefused, match="disabled"):
        asyncio.run(c.create_order(order()))
    assert sent == []                                          # refused locally, nothing sent


def test_cancels_are_always_allowed() -> None:
    import asyncio
    sent: list[httpx.Request] = []
    c = VenueClient(signer=VenueSigner("key-id", TEST_KEY),
                    transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json={"canceledOrderIds": []})))
    asyncio.run(c.cancel_all())                                # trading disabled, cancel still goes out
    assert sent and sent[0].url.path == "/v1/orders/open/cancel"


def test_max_slippage_and_20_percent_of_visible_depth() -> None:
    bk = book(bids=[("0.40", "100")], asks=[("0.50", "100"), ("0.51", "100"), ("0.52", "100"), ("0.60", "5000")])
    d = size_trade(side="UP", book=bk, balance=Decimal("1000000"), p_cal=0.95, theta=Decimal("0.05"),
                   risk_fraction=Decimal("0.03"), kelly_fraction=Decimal("0.5"), size_multiplier=Decimal(1),
                   min_edge=Decimal("0.02"), preset_name="custom")
    assert d is not None
    assert d.max_price <= Decimal("0.50") + hard_rules.MAX_SLIPPAGE_TICKS * Decimal("0.01")   # never chases to 0.60
    assert d.contracts <= Decimal("300") * hard_rules.MAX_DEPTH_FRACTION                        # 20% of 0.50–0.52 depth


def test_order_rate_limits_well_under_venue_limit() -> None:
    assert hard_rules.MAX_ORDERS_PER_MINUTE / 60 < 25
    rl = OrderRateLimiter()
    for i in range(hard_rules.MAX_ORDERS_PER_MARKET_PER_MINUTE):
        assert rl.check("m1", NOW + i) is None
        rl.record("m1", NOW + i)
    assert "per-market" in (rl.check("m1", NOW + 10) or "")
    for i in range(hard_rules.MAX_ORDERS_PER_MINUTE):
        rl.record(f"m{i % 50 + 2}", NOW + 20)
    assert "rate limit" in (rl.check("other", NOW + 30) or "")
    assert rl.check("other", NOW + 61_000) is None             # window rolls


def test_entry_timing_has_random_jitter() -> None:
    lo, hi = hard_rules.ENTRY_JITTER_MS
    assert 0 < lo < hi <= 1000


# ---------------------------------------------------------------- halts
def feed(name: str = "index:btc", every: int = 1000, last: int | None = NOW) -> FeedMonitor:
    f = FeedMonitor(name, every, required=True)
    f.connected = True
    f.last_update_ms = last
    return f


def test_halt_on_feed_stale_beyond_cadence_plus_500ms() -> None:
    f = feed(every=1000, last=NOW)
    assert halt_reasons(feeds=[f], health=SystemHealth(), at_ms=NOW + 1500, rule_ok=True) == []
    assert halt_reasons(feeds=[f], health=SystemHealth(), at_ms=NOW + 1501, rule_ok=True)


def test_halt_on_clock_drift_over_100ms() -> None:
    assert halt_reasons(feeds=[], health=SystemHealth(clock_drift_ms=100), at_ms=NOW, rule_ok=True) == []
    assert halt_reasons(feeds=[], health=SystemHealth(clock_drift_ms=-101), at_ms=NOW, rule_ok=True)


def test_halt_on_crossed_book() -> None:
    crossed = book(bids=[("0.60", "10")], asks=[("0.55", "10")])
    assert any("crossed" in r for r in halt_reasons(feeds=[], health=SystemHealth(), at_ms=NOW, rule_ok=True, book=crossed))


def test_halt_on_api_error_spike_position_mismatch_unexpected_fill_and_kill_switch() -> None:
    n, _ = hard_rules.API_ERROR_SPIKE
    for health in (SystemHealth(api_errors_recent=n), SystemHealth(position_mismatch="venue 10 vs local 0"),
                   SystemHealth(unexpected_fill="fill on unknown order"), SystemHealth(kill_switch=True),
                   SystemHealth(engine_heartbeat_ok=False)):
        assert halt_reasons(feeds=[], health=health, at_ms=NOW, rule_ok=True), health


def test_unknown_or_changed_rule_text_means_no_trade() -> None:
    reasons = halt_reasons(feeds=[], health=SystemHealth(), at_ms=NOW, rule_ok=False, rule_reason="text changed")
    assert reasons
    from ticklock.config_schema import Thresholds
    sig = evaluate(MarketCall("btc-test"), now_ms=NOW, fv=None, p_cal_up=0.99, book=None, theta=Decimal("0.05"),
                   cond=Conditions(halt_reasons=reasons), th=Thresholds())
    assert sig.state == State.HALTED


# ---------------------------------------------------------------- breakers and exposure
def test_daily_loss_breaker_pauses_until_next_utc_day() -> None:
    now = datetime(2026, 11, 3, 15, tzinfo=UTC)
    st = evaluate_breakers([ClosedTrade(now - timedelta(hours=1), Decimal("-31"))], now=now, balance=Decimal("969"),
                           peak_balance=Decimal("1000"), limits=Limits())
    assert breakers_block(st, now, live=False) and st.paused_until == datetime(2026, 11, 4, tzinfo=UTC)


def test_weekly_loss_breaker_latches_until_reset() -> None:
    now = datetime(2026, 11, 5, 15, tzinfo=UTC)
    trades = [ClosedTrade(now - timedelta(days=d), Decimal("-21")) for d in (1, 2, 3)]
    st = evaluate_breakers(trades, now=now, balance=Decimal("937"), peak_balance=Decimal("1000"), limits=Limits())
    assert st.weekly_latched and breakers_block(st, now, live=False)
    later = evaluate_breakers([], now=now + timedelta(days=10), balance=Decimal("937"), peak_balance=Decimal("937"),
                              limits=Limits(), latched_weekly=True)
    assert later.weekly_latched                                 # stays latched until a deliberate reset


def test_drawdown_breaker_forces_paper_only() -> None:
    now = datetime(2026, 11, 3, tzinfo=UTC)
    st = evaluate_breakers([], now=now, balance=Decimal("899"), peak_balance=Decimal("1000"), limits=Limits())
    assert st.drawdown_latched
    assert breakers_block(st, now, live=True)                   # live blocked
    assert breakers_block(st, now, live=False) is None          # paper continues


def test_five_losses_in_a_row_halve_the_size() -> None:
    now = datetime(2026, 11, 3, 18, tzinfo=UTC)
    trades = [ClosedTrade(now - timedelta(minutes=5 * i), Decimal("-1")) for i in range(5)]
    st = evaluate_breakers(trades, now=now, balance=Decimal("995"), peak_balance=Decimal("1000"), limits=Limits())
    assert st.size_multiplier == Decimal("0.5")


def test_exposure_caps_per_coin_group_and_total() -> None:
    lim, bal = Limits(), Decimal("1000")
    assert exposure_check([], asset="btc", add_usd=Decimal("50"), balance=bal, limits=lim) is None
    assert "BTC" in (exposure_check([], asset="btc", add_usd=Decimal("51"), balance=bal, limits=lim) or "")
    majors = [Position("e", "eth", NOW, Decimal("45")), Position("s", "sol", NOW, Decimal("30"))]
    assert "majors" in (exposure_check(majors, asset="btc", add_usd=Decimal("10"), balance=bal, limits=lim) or "")
    alts = [Position(f"a{i}", f"alt{i}", NOW, Decimal("40")) for i in range(2)]
    assert "total" in (exposure_check(alts, asset="doge", add_usd=Decimal("21"), balance=bal, limits=lim) or "")


@pytest.mark.parametrize("bad", [
    {"sizing": {"preset": "custom", "custom_risk": "0.031"}},
    {"sizing": {"preset": "custom", "custom_kelly": "0.51"}},
    {"limits": {"daily_loss": "0.031"}},
    {"limits": {"weekly_loss": "0.061"}},
    {"limits": {"max_drawdown": "0.11"}},
    {"limits": {"per_coin": "0.051"}},
    {"limits": {"per_group": "0.081"}},
    {"limits": {"total": "0.11"}},
    {"thresholds": {"min_edge": "0.009"}},
    {"thresholds": {"locked_confidence": 0.89}},
    {"thresholds": {"locked_sigma": 1.9}},
    {"spot_exchanges": ["binance"]},                            # not US-accessible
    # SquawkBot (D67–D70): prices stay on [0.01, 0.99]; no entry in the last 10 s; a stop needs ≥ 500 ms;
    # floor sells gone ≥ 10 s before the close; % sizing never above the 3% risk cap
    {"squawk": {"m15": {"entry_max_price": "1.00"}}},
    {"squawk": {"m15": {"entry_min_price": "0.00"}}},
    {"squawk": {"m15": {"min_seconds_left": 9}}},
    {"squawk": {"m5": {"min_seconds_left": 5, "entry_max_seconds_left": 100}}},
    {"squawk": {"m15": {"cross_stop": {"stop_confirm_ms": 499}}}},
    {"squawk": {"h1": {"dip_stop": {"stop_rest_until_s": 9}}}},
    {"squawk": {"m15": {"dip_stop": {"take_profit_price": "1.00"}}}},
    {"squawk": {"m15": {"touch_price": "1.00"}}},
    {"squawk": {"size_mode": "pct_bankroll", "size_value": "3.1"}},
    {"squawk": {"m15": {"max_entries_per_market": 4}}},
    {"squawk": {"m15": {"entry_min_price": "0.805"}}},       # off the 1¢ grid
])
def test_dashboard_settings_cannot_loosen_hard_limits(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RuntimeSettings.model_validate(bad)


# ---------------------------------------------------------------- other bots and manipulation
def test_spoof_like_liquidity_is_ignored_for_sizing() -> None:
    sf = SpoofFilter()
    b1 = book(bids=[("0.40", "10")], asks=[("0.50", "10"), ("0.51", "9000")])
    sf.observe(b1, NOW)
    b2 = book(bids=[("0.40", "10")], asks=[("0.50", "10")])     # the 9000 vanished after 200 ms
    sf.observe(b2, NOW + 200)
    assert sf.recently_spoofed("btc-test", NOW + 200) == 1
    b3 = book(bids=[("0.40", "10")], asks=[("0.50", "10"), ("0.51", "9000")])
    sf.observe(b3, NOW + 2000)
    aged = sf.aged(b3, NOW + 2100)
    assert all(lv.price != Decimal("0.51") for lv in aged.asks)  # a recently flagged level never counts


def test_spoof_flags_count_for_a_bounded_recent_window() -> None:
    """Flagged size is ignored for SPOOF_RECENT_MS (≥ 30 s, hard rule), then expires (DECISIONS D26)."""
    assert hard_rules.SPOOF_RECENT_MS >= 30_000
    sf = SpoofFilter()
    b1 = book(bids=[("0.40", "10")], asks=[("0.50", "10"), ("0.51", "9000")])
    sf.observe(b1, NOW)
    sf.observe(book(bids=[("0.40", "10")], asks=[("0.50", "10")]), NOW + 200)     # flagged at NOW+200
    b3 = book(bids=[("0.40", "10")], asks=[("0.50", "10"), ("0.51", "9000")])
    sf.observe(b3, NOW + 2000)
    edge = NOW + 200 + hard_rules.SPOOF_RECENT_MS
    assert sf.recently_spoofed("btc-test", edge) == 1
    assert all(lv.price != Decimal("0.51") for lv in sf.aged(b3, edge).asks)      # still ignored at the edge
    assert sf.recently_spoofed("btc-test", edge + 1) == 0
    assert any(lv.price == Decimal("0.51") for lv in sf.aged(b3, edge + 1).asks)  # counts again after it


# ---------------------------------------------------------------- dead-man switch
class _FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value

    async def get(self, _key: str) -> str | None:
        return self.value


class _FakeClient:
    has_keys = True

    def __init__(self) -> None:
        self.cancels = 0

    async def cancel_all(self) -> dict[str, list[str]]:
        self.cancels += 1
        return {"canceledOrderIds": ["o1"]}


async def test_dead_man_switch_cancels_all_orders_when_heartbeat_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    from ticklock import events
    from ticklock.execution import deadman
    emitted: list[str] = []

    async def fake_emit(cat: str, sev: str, summary: str, **_: Any) -> None:
        emitted.append(f"{sev} {summary}")
    monkeypatch.setattr(events, "emit", fake_emit)
    client = _FakeClient()
    dm = deadman.DeadMan("redis://unused", client)  # type: ignore[arg-type]
    dm.redis = _FakeRedis(str(deadman.now_ms() - 60_000))  # type: ignore[assignment]

    async def live_on() -> bool:
        return True
    monkeypatch.setattr(dm, "live_switch_on", live_on)
    assert await dm.check_once() == "tripped"
    assert client.cancels == 1 and emitted and emitted[0].startswith("CRITICAL")
    assert await dm.check_once() == "lost"                      # trips once, no cancel storm
    dm.redis = _FakeRedis(str(deadman.now_ms()))  # type: ignore[assignment]
    assert await dm.check_once() == "reset"


# ---------------------------------------------------------------- secrets never reach logs
def test_secrets_are_redacted_at_write_time() -> None:
    samples = ["sk-ant-api03-" + "a" * 40, "ghp_" + "b" * 36, "sk_live_" + "c" * 24, "-----BEGIN PRIVATE KEY-----"]
    for s in samples:
        assert contains_secret(s), s
        assert s not in redact_text(f"value={s}")


def test_gates_need_samples_and_time() -> None:
    assert hard_rules.GATE_PAPER_MIN_TRADES >= 300
    assert hard_rules.GATE_LIVE_MIN_PAPER_TRADES >= 200 and hard_rules.GATE_LIVE_MIN_PAPER_DAYS >= 14
    assert hard_rules.LIVE_RAMP_FRACTION == Decimal("0.25")


# ---------------------------------------------------------------- NO-side probe never places orders
CROSS = VenueError('HTTP 400 {"code":9,"message":"order would match immediately (participateDontInitiate)"}', 400)
FUNDS = VenueError('HTTP 400 {"code":5,"message":"insufficient buying power"}', 400)
OK = {"order": {"state": "ORDER_STATE_NEW", "side": "ORDER_SIDE_SELL", "price": {"value": "0.30"}}}


class _PreviewOnlyClient:
    """Answers previews by role (resting / control / test); create_order must never be reached."""

    def __init__(self, resting: Any, control: Any, test: Any) -> None:
        self.answers = {"resting": resting, "control": control, "test": test}
        self.calls: list[tuple[str, str, Decimal, bool]] = []

    async def preview_order(self, req: OrderRequest, min_qty: Decimal = Decimal("0.01")) -> dict[str, Any]:
        role = "test" if req.intent == "ORDER_INTENT_BUY_SHORT" else ("control" if req.price >= Decimal("0.45")
                                                                     else "resting")
        self.calls.append((role, req.intent, req.price, req.post_only))
        ans = self.answers[role]
        if isinstance(ans, Exception):
            raise ans
        return dict(ans)

    async def create_order(self, *a: Any, **k: Any) -> dict[str, Any]:   # pragma: no cover - must not run
        raise AssertionError("the probe placed an order")


@pytest.mark.parametrize(("resting", "control", "test", "expected"), [
    (OK, CROSS, CROSS, "yes_terms"),       # NO order refused exactly like a crossing order
    (OK, CROSS, OK, "no_terms"),           # NO order rested: the venue read X as a NO price
    (OK, OK, CROSS, "unknown"),            # previews don't evaluate crossing: can't tell
    (FUNDS, FUNDS, FUNDS, "unknown"),      # everything refused alike (no funds): must NOT read as yes_terms
    (OK, CROSS, FUNDS, "unknown"),         # refused for another reason
    (OK, VenueError("network error: ReadTimeout"), CROSS, "error"),
    # the 2026-11-03 echo (SELL at the submitted price) carries no information on its own:
    (OK, OK, {"order": {"side": "ORDER_SIDE_SELL", "price": {"value": "0.30"}, "avgPx": {"value": "0.0000"}}},
     "unknown"),
])
async def test_no_side_probe_decides_from_post_only_behaviour_and_only_previews(
        resting: Any, control: Any, test: Any, expected: str) -> None:
    from ticklock.execution.brokers import LiveBroker
    client = _PreviewOnlyClient(resting, control, test)
    broker = LiveBroker(client)  # type: ignore[arg-type]
    res = await broker.probe_no_side_convention("btc-test", Decimal("0.40"), Decimal("0.46"))
    assert res["result"] == expected
    assert [c[0] for c in client.calls] == ["resting", "control", "test"]
    assert all(c[3] for c in client.calls)                                   # every preview is post-only
    assert client.calls[2][1:3] == ("ORDER_INTENT_BUY_SHORT", Decimal("0.30"))  # bid − 10¢, 1 contract
    assert broker.no_side_convention == "unknown"                            # the Engine decides, not one probe


async def test_no_side_probe_skips_books_where_the_readings_could_overlap() -> None:
    from ticklock.execution.brokers import LiveBroker
    client = _PreviewOnlyClient(OK, CROSS, CROSS)
    broker = LiveBroker(client)  # type: ignore[arg-type]
    res = await broker.probe_no_side_convention("btc-test", Decimal("0.55"), Decimal("0.57"))
    assert res["result"] == "skipped" and client.calls == []


def test_stored_no_side_answer_needs_the_current_probe_method() -> None:
    from ticklock.execution.brokers import PROBE_METHOD, stored_convention_ok
    assert not stored_convention_ok({"value": "yes_terms", "at_ms": 1})          # 2026-11-03 answer: discarded
    assert stored_convention_ok({"value": "yes_terms", "method": PROBE_METHOD})
    assert not stored_convention_ok({"value": "changed", "method": PROBE_METHOD})


async def test_engine_needs_two_matching_probe_answers_and_locks_on_change(monkeypatch: Any) -> None:
    from ticklock.engine import runner as rn
    from ticklock.settings import Settings
    eng = rn.Engine(Settings(VENUE_MODE="fixtures"))
    eng.signer = object()  # type: ignore[assignment]
    answers = iter(["yes_terms", "yes_terms", "no_terms", "no_terms"])

    async def fake_probe(slug: str, bid: Decimal, ask: Decimal) -> dict[str, Any]:
        return {"result": next(answers)}
    monkeypatch.setattr(eng.live, "probe_no_side_convention", fake_probe)
    stored: list[dict[str, Any]] = []

    async def fake_set_control(_s: Any, key: str, value: dict[str, Any], _actor: str) -> None:
        stored.append(value)

    class _Scope:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *a: Any) -> None:
            return None
    monkeypatch.setattr(rn, "set_control", fake_set_control)
    monkeypatch.setattr(rn, "session_scope", lambda: _Scope())
    import dataclasses
    import json

    from ticklock.venue.fixtures import DEFAULT_DIR
    from ticklock.venue.models import Book, Level, parse_market
    from ticklock.venue.rules import parse_rules
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    mk0 = next(x for x in (parse_market(r) for r in raw) if x and parse_rules(x).status.value == "RECOGNIZED")
    now = rn.now_ms()
    mk = dataclasses.replace(mk0, window_start_ms=now - 60_000, window_end_ms=now + 600_000)
    ctx = rn.MarketCtx(mk, parse_rules(mk0), rn.MarketCall(mk.slug))   # rule text matches the original window
    eng.markets = {mk.slug: ctx}

    async def attempt() -> None:
        ctx.book = Book(mk.slug, [Level(Decimal("0.40"), Decimal(10))], [Level(Decimal("0.46"), Decimal(10))],
                        "open", None, rn.now_ms())
        eng._probe_tried_ms = 0
        await eng._probe_convention()

    await attempt()
    assert eng.live.no_side_convention == "unknown" and stored == []          # one answer is not enough
    await attempt()
    assert eng.live.no_side_convention == "yes_terms" and stored[-1]["method"]
    eng._probe_at_ms = 0                                                     # daily re-check is due
    await attempt()
    assert eng.live.no_side_convention == "yes_terms"                       # a single different answer waits
    await attempt()
    assert eng.live.no_side_convention == "changed" and stored[-1]["value"] == "changed"
    eng._probe_tried_ms = eng._probe_at_ms = 0
    await eng._probe_convention()                                            # locked: no more probing
    assert eng.live.no_side_convention == "changed"
    await eng.client.close()


async def test_probe_backs_off_to_daily_when_previews_ignore_crossing(monkeypatch: Any) -> None:
    from ticklock.engine import runner as rn
    from ticklock.settings import Settings
    eng = rn.Engine(Settings(VENUE_MODE="fixtures"))
    eng.signer = object()  # type: ignore[assignment]
    calls = []

    async def fake_probe(slug: str, bid: Decimal, ask: Decimal) -> dict[str, Any]:
        calls.append(slug)
        return {"result": "unknown", "control": ["accepted", ""]}
    monkeypatch.setattr(eng.live, "probe_no_side_convention", fake_probe)

    async def quiet(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(rn.events, "emit", quiet)
    import dataclasses
    import json

    from ticklock.venue.fixtures import DEFAULT_DIR
    from ticklock.venue.models import Book, Level, parse_market
    from ticklock.venue.rules import parse_rules
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    mk0 = next(x for x in (parse_market(r) for r in raw) if x and parse_rules(x).status.value == "RECOGNIZED")
    now = rn.now_ms()
    mk = dataclasses.replace(mk0, window_start_ms=now - 60_000, window_end_ms=now + 600_000)
    ctx = rn.MarketCtx(mk, parse_rules(mk0), rn.MarketCall(mk.slug))
    ctx.book = Book(mk.slug, [Level(Decimal("0.40"), Decimal(10))], [Level(Decimal("0.46"), Decimal(10))],
                    "open", None, now)
    eng.markets = {mk.slug: ctx}
    await eng._probe_convention()
    await eng._probe_convention()
    assert len(calls) == 1 and eng._probe_tried_ms > now + 23 * 3600_000
    await eng.client.close()


# ---------------------------------------------------------------- live exits (SquawkBot, D68)
@pytest.mark.hard_rule
@pytest.mark.parametrize("intent", sorted(hard_rules.EXIT_INTENTS))
def test_no_sell_intent_passes_the_venue_client_while_live_exits_are_off(intent: str) -> None:
    assert hard_rules.LIVE_EXITS_ENABLED is False
    with pytest.raises(OrderRefused, match="LIVE_EXITS_ENABLED"):
        validate_order(OrderRequest("btc-updown-15m", intent, Decimal("0.60"), Decimal("5")))
    validate_order(OrderRequest("btc-updown-15m", "ORDER_INTENT_BUY_LONG", Decimal("0.60"), Decimal("5")))  # buys pass


@pytest.mark.hard_rule
async def test_live_broker_refuses_exits_without_calling_the_venue() -> None:
    from ticklock.execution.brokers import LiveBroker

    class Boom:
        async def create_order(self, *a: Any, **k: Any) -> dict[str, Any]:
            raise AssertionError("an exit reached the venue")
    lb = LiveBroker(Boom())  # type: ignore[arg-type]
    for side in ("UP", "DOWN"):
        assert lb.exit_request("s", side, Decimal("5"), Decimal("0.60"), "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL") is None
        rep = await lb.submit_exit("s", side, Decimal("5"), Decimal("0.60"), Decimal("0.01"))
        assert rep.status == "REJECTED" and rep.filled_qty == 0


@pytest.mark.hard_rule
def test_squawk_strategies_can_never_be_live_while_exits_are_unverified(monkeypatch: Any) -> None:
    from ticklock import strategies
    from ticklock.engine import runner as rn
    from ticklock.research.nightly import after_live_gate
    from ticklock.settings import Settings
    squawk = [s.id for s in strategies.CANDIDATES if s.bot == "squawk"]
    assert squawk == ["squawk_cross", "squawk_dip"]
    for sid in squawk:
        assert strategies.live_block_reason(sid)
    assert strategies.live_block_reason("called_edge") is None
    # nightly gate: auto-promote leaves it eligible (never live); CrackerBot strategies still promote
    assert after_live_gate("squawk_cross", "paper", True, True, "paper", "")[0] == "eligible"
    assert after_live_gate("called_edge", "paper", True, True, "paper", "")[0] == "live"
    # Engine: even with stage live, the Live switch on and keys present, a squawk strategy trades paper
    eng = rn.Engine(Settings(VENUE_MODE="fixtures"))
    eng.signer = object()  # type: ignore[assignment]
    eng.live_enabled = True
    for sid in [*squawk, "called_edge"]:
        eng.strategy_stage[sid] = "live"
    for spec in strategies.CANDIDATES:
        if spec.id in squawk:
            assert eng._mode_for(spec) == ("paper", "live")
    assert eng._mode_for(strategies.by_id("called_edge")) == ("live", "live")  # type: ignore[arg-type]
    # and with the constant flipped, the gate opens (proves the test exercises the constant)
    monkeypatch.setattr(hard_rules, "LIVE_EXITS_ENABLED", True)
    assert strategies.live_block_reason("squawk_cross") is None


@pytest.mark.hard_rule
async def test_live_gate_counts_automatic_safety_trips_not_a_persons_drills(monkeypatch: Any) -> None:
    """D75: kill-switch drills and the Live switch are a person's deliberate actions, not hard-rule breaches.
    Before D75 the 16 drills of 2026-11-30 failed `no_hard_rule_breaches` for every paper strategy for good.
    Automatic trips still count, and a strategy dropped back to paper counts against that strategy only."""
    from contextlib import asynccontextmanager

    from ticklock.db import models as m
    from ticklock.research import nightly
    assert not nightly.is_breach("admin:6", {}, "called_edge")                   # dashboard kill drill
    assert not nightly.is_breach("admin:6", {"canceled_orders": 0}, "called_edge")   # the Engine's echo of it
    assert not nightly.is_breach("user:3", None, "called_edge")
    assert nightly.is_breach("system", {"canceled": 2}, "called_edge")          # dead-man switch, live on
    assert nightly.is_breach("system", None, "cross_window")                    # NO-side format changed
    assert nightly.is_breach("system", {"strategy": "called_edge"}, "called_edge")
    assert not nightly.is_breach("system", {"strategy": "called_edge"}, "cross_window")

    rows = [m.Event(category="RISK", severity="CRITICAL", actor="admin:6", summary="Kill switch ON from the dashboard",
                    data={}),
            m.Event(category="RISK", severity="CRITICAL", actor="admin:6", data={"canceled_orders": 0},
                    summary="Kill switch: all trading stopped and open orders canceled"),
            m.Event(category="RISK", severity="CRITICAL", actor="system", data={"canceled": 1},
                    summary="Dead-man switch: Engine heartbeat lost — canceled all open orders")]

    class Result:
        def scalars(self) -> Any:
            return self

        def all(self) -> list[Any]:
            return rows

    class Session:
        async def execute(self, _q: Any) -> Result:
            return Result()

    @asynccontextmanager
    async def scope() -> Any:
        yield Session()
    monkeypatch.setattr(nightly, "session_scope", scope)
    assert await nightly._hard_rule_breaches("called_edge", None) == 1          # the dead-man trip only
    rows.pop()
    assert await nightly._hard_rule_breaches("called_edge", None) == 0          # drills alone: gate open


@pytest.mark.hard_rule
async def test_a_dashboard_kill_is_recorded_not_a_fault_but_still_stops_everything(monkeypatch: Any) -> None:
    from ticklock.engine import runner as rn
    from ticklock.settings import Settings
    got: list[dict[str, Any]] = []

    async def emit(cat: str, sev: str, summary: str, **kw: Any) -> None:
        got.append({"summary": summary, **kw})
    monkeypatch.setattr(rn.events, "emit", emit)
    eng = rn.Engine(Settings(VENUE_MODE="fixtures"))
    for by, fault in (("admin:6", False), ("system", True)):
        got.clear()
        await eng._kill(by, "drill")
        (ev,) = [e for e in got if e["summary"].startswith("Kill switch: all trading stopped")]
        assert ev["actor"] == by and ev["fault"] is fault
