"""Call ledger: each type of call is recorded once, with timing and price, and graded."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from ticklock.research.calls import summarize, tally
from ticklock.research.calls_backfill import build_history_row
from ticklock.signals.engine import Signal, State
from ticklock.signals.ledger import CallLedger, history_reads
from ticklock.venue.models import Book, Level

TH = Decimal("0.0695")


def sig(state: State, p_up: float | None, side: str | None = None, conf: float | None = None) -> Signal:
    return Signal("m", state, side, conf, p_up, None, None, "", {})


def book(bid: str, ask: str) -> Book:
    return Book("m", [Level(Decimal(bid), Decimal(10))], [Level(Decimal(ask), Decimal(10))], "open", None, 0)


def test_checkpoints_firsts_and_grading() -> None:
    led = CallLedger()
    led.observe(sig(State.UNDECIDED, 0.52, "UP", 0.52), 0.02, book("0.50", "0.52"), TH)
    led.observe(sig(State.LEAN, 0.60, "UP", 0.60), 0.11, book("0.55", "0.57"), TH)      # passes 10%
    led.observe(sig(State.CALLED, 0.80, "UP", 0.80), 0.30, book("0.70", "0.72"), TH)    # passes 25%
    led.observe(sig(State.FLIPPED, 0.20, "DOWN", 0.80), 0.55, book("0.20", "0.22"), TH)  # passes 50%
    led.observe(sig(State.LOCKED, 0.02, "DOWN", 0.98), 0.95, book("0.02", "0.03"), TH)   # passes 75, 90
    assert set(led.reads) == {"cp10", "cp25", "cp50", "cp75", "cp90", "lean", "called", "locked"}
    assert led.reads["cp10"]["side"] == "UP" and led.reads["cp10"]["price"] == 0.57       # UP costs the ask
    assert led.reads["cp50"]["side"] == "DOWN" and led.reads["cp50"]["price"] == 0.80     # DOWN costs 1 − bid
    assert led.reads["called"]["frac"] == 0.30 and led.flips == 1
    # CALLED UP, flipped to DOWN and stayed there: the final call is graded wrong although DOWN won (D36)
    row = led.row(outcome="DOWN", result="LOSS", final_side="DOWN", final_state="LOCKED", final_conf=0.98,
                  first_side="UP")
    r = row["reads"]
    assert r["final"]["side"] == "DOWN" and r["final"]["right"] is False and r["final"]["flipped_from"] == "UP"
    assert r["called"]["right"] is False and r["locked"]["right"] is True and r["cp10"]["right"] is False
    assert r["cp10"]["fee"] is not None and row["observed_from"] == 0.02


def test_an_engine_started_late_cannot_backdate_checkpoints() -> None:
    led = CallLedger()
    led.observe(sig(State.CALLED, 0.85, "UP", 0.85), 0.60, book("0.80", "0.82"), TH)
    assert "cp10" not in led.reads and "cp50" not in led.reads and "called" in led.reads
    led.observe(sig(State.CALLED, 0.86, "UP", 0.86), 0.76, book("0.80", "0.82"), TH)
    assert "cp75" in led.reads


def test_tally_reports_ci_break_even_and_edge() -> None:
    reads = [{"side": "UP", "conf": 0.8, "price": 0.6, "fee": 0.02, "frac": 0.2, "right": True}] * 8 + \
            [{"side": "UP", "conf": 0.8, "price": 0.6, "fee": 0.02, "frac": 0.2, "right": False}] * 2
    t = tally(reads)
    assert t["n"] == 10 and t["accuracy"] == 0.8 and t["ci"][0] < 0.8 < t["ci"][1]
    assert abs(t["break_even"] - 0.62) < 1e-9 and abs(t["edge"] - 0.18) < 1e-9
    assert abs(t["calibration_gap"]) < 1e-9


def test_summary_groups_by_type_band_and_horizon() -> None:
    rows = [{"horizon": "15m", "asset": "btc", "reads": {"called": {"side": "UP", "conf": 0.82, "price": 0.7,
                                                                    "fee": 0.01, "frac": 0.3, "right": True}}},
            {"horizon": "1h", "asset": "eth", "reads": {"called": {"side": "DOWN", "conf": 0.91, "price": None,
                                                                   "fee": None, "frac": 0.5, "right": False}}}]
    out = summarize(rows)
    called = next(t for t in out["types"] if t["type"] == "called")
    assert called["n"] == 2 and called["n_priced"] == 1
    assert {b["band"] for b in called["bands"]} == {"80–90%", "90–97%"}
    assert {h["horizon"] for h in called["horizons"]} == {"15m", "1h"}


def test_history_rebuild_from_logged_state_changes() -> None:
    start = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    mk = SimpleNamespace(slug="m", asset="btc", horizon="15m", window_start=start,
                         window_end=start + timedelta(minutes=15))
    evs = [(start + timedelta(minutes=3), "LEAN", "UP", 0.6, 0.55),
           (start + timedelta(minutes=6), "CALLED", "UP", 0.78, 0.66),
           (start + timedelta(minutes=14), "LOCKED", "UP", 0.98, 0.95),
           (start + timedelta(minutes=16), "LOCKED", "DOWN", 0.99, 0.9)]          # after the close: ignored
    row = build_history_row(mk, evs, ("UP", {"outcome": "UP", "result": "WIN"}), {"15m"})
    r = row["reads"]
    assert r["lean"]["frac"] == 0.2 and r["called"]["conf"] == 0.78 and r["locked"]["side"] == "UP"
    assert r["final"]["right"] is True and row["source"] == "history" and row["traded_window"] is True
    assert "cp25" not in r                                                         # no checkpoint reads in history
    assert abs(r["called"]["fee"] - 0.095 * 0.66 * 0.34) < 1e-9     # no coefficient on the market → the highest tier
    assert history_reads([(0.1, "NOT_A_STATE", "UP", 0.6, None)], "UP") == {}


async def test_engine_ticks_feed_the_ledger_and_grading_writes_the_record(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import dataclasses
    import json

    from ticklock.db import models as m
    from ticklock.engine import runner as rn
    from ticklock.settings import Settings
    from ticklock.venue.fixtures import DEFAULT_DIR
    from ticklock.venue.models import parse_market
    from ticklock.venue.rules import parse_rules

    eng = rn.Engine(Settings(VENUE_MODE="fixtures"))
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    mk0 = next(x for x in (parse_market(r) for r in raw) if x and parse_rules(x).status.value == "RECOGNIZED")
    mk = dataclasses.replace(mk0, window_start_ms=0, window_end_ms=1000)
    ctx = rn.MarketCtx(mk, parse_rules(mk0), rn.MarketCall(mk.slug))
    ctx.ledger.observe(sig(State.CALLED, 0.8, "UP", 0.8), 0.3, book("0.70", "0.72"), TH)
    ctx.signal = sig(State.CALLED, 0.8, "UP", 0.8)
    ctx.call.called_side = "UP"
    added: list = []

    class FakeSession:
        def add(self, obj) -> None:  # type: ignore[no-untyped-def]
            added.append(obj)

        async def merge(self, obj):  # type: ignore[no-untyped-def]
            added.append(obj)
            return obj

    class Scope:
        async def __aenter__(self):  # type: ignore[no-untyped-def]
            return FakeSession()

        async def __aexit__(self, *a) -> None:  # type: ignore[no-untyped-def]
            return None

    async def noop(*a, **k) -> None:  # type: ignore[no-untyped-def]
        return None
    monkeypatch.setattr(rn, "session_scope", lambda: Scope())
    monkeypatch.setattr(rn, "upsert_market", noop)
    monkeypatch.setattr(rn.events, "emit", noop)
    monkeypatch.setattr(eng, "_close_positions", noop)
    fed: list = []

    async def feed(item):  # type: ignore[no-untyped-def]
        fed.append(item)
    monkeypatch.setattr(eng, "_feed_signal", feed)
    ctx.ledger.flips = 1                                  # it flipped once on the way (and came back)
    eng.runtime = eng.runtime.model_copy(update={"windows": [mk.horizon]})   # a window the bot calls
    await eng._grade(ctx, "UP")
    rec = next(o for o in added if isinstance(o, m.CallRecord))
    assert rec.source == "live" and rec.result == "WIN" and rec.final_side == "UP"
    assert rec.reads["called"]["right"] is True and rec.reads["final"]["conf"] == 0.8
    # the feed's result carries the flip, so today's tally and its marks count it as wrong (D42)
    res = [f for f in fed if f.get("state") == "RESOLVED"]
    assert res and res[0]["flipped"] is True and res[0]["result"] == "WIN"
    await eng.client.close()
