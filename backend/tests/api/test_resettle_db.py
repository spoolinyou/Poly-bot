"""Windows voided or never graded while the settlement scan was stuck get the venue's result back (D74)."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.signals.resettle import resettle
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import UpDownMarket, parse_market

WS = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
REC = json.loads((DEFAULT_DIR / "market_resolved_no_price_to_beat.json").read_text())


def _venue(slug: str, side: str | None) -> UpDownMarket:
    mk = parse_market(REC["no_price_to_beat"]["market"])
    assert mk is not None
    return dataclasses.replace(mk, slug=slug, resolved_outcome=side,
                               status="MARKET_STATUS_RESOLVED" if side else "MARKET_STATUS_CLOSED")


def _market(slug: str, start: datetime) -> m.Market:
    return m.Market(slug=slug, market_id="1", asset="btc", horizon="5m", index_symbol="BRTI", window_start=start,
                    window_end=start + timedelta(minutes=5), price_to_beat=Decimal("46406.25"), settlement_price=None,
                    price_decimals=2, fee_coefficient=Decimal("0.11"), tick_size=Decimal("0.01"), min_qty=Decimal("1"),
                    rule_status="RECOGNIZED", rule_template_id="t", rules_text="", status="MARKET_STATUS_OPEN",
                    outcome=None)


def _trade(tid: str, slug: str, side: str, outcome: str | None, closed: bool) -> m.BotTrade:
    return m.BotTrade(id=tid, mode="paper", slug=slug, asset="btc", horizon="5m", side=side, qty=Decimal(10),
                      avg_cost=Decimal("0.70"), fees=Decimal("0.20"), state_at_entry="CALLED", confidence_at_entry=0.8,
                      edge_at_entry=0.05, opened_at=WS + timedelta(minutes=1),
                      closed_at=WS + timedelta(minutes=7) if closed else None,
                      exit_reason="RESOLVED" if closed else None, outcome=outcome,
                      pnl=Decimal(0) if closed else None, strategy_id="called_edge", strategy_version=1,
                      config_hash="h", trace_id="t", hour_utc=8)


@pytest.fixture
async def clean(app: Any) -> Any:
    """The test database is shared by the whole run: take these rows out again so tallies elsewhere don't
    count them."""
    yield
    async with session_scope() as s:
        for model in (m.SignalEvent, m.CallRecord, m.BotTrade, m.Market):
            await s.execute(delete(model).where(model.slug.like("rs-%")))


async def test_voided_and_never_graded_windows_get_the_venue_result_once(clean: Any) -> None:
    voided, flipped, lost, nocall, unresolved = "rs-void", "rs-flip", "rs-lost", "rs-nocall", "rs-unresolved"
    async with session_scope() as s:
        for i, slug in enumerate((voided, flipped, lost, nocall, unresolved)):
            s.add(_market(slug, WS + timedelta(minutes=5 * i)))
        # a window the Engine voided after 2 hours: called DOWN, the venue paid DOWN
        s.add(m.CallRecord(slug=voided, asset="btc", horizon="5m", window_start=WS, window_end=WS + timedelta(minutes=5),
                           outcome=None, result="VOID", final_side="DOWN", final_state="CALLED", observed_from=0.0,
                           flips=0, source="live", traded_window=True,
                           reads={"called": {"side": "DOWN", "frac": 0.2, "state": "CALLED", "right": None},
                                  "cp50": {"side": "UP", "frac": 0.5, "right": None},
                                  "final": {"side": "DOWN", "state": "CALLED", "conf": 0.8, "right": None}}))
        s.add(m.SignalEvent(slug=voided, state="RESOLVED", side="DOWN", reason="VOID (outcome none)",
                            inputs={"outcome": None, "result": "VOID"}, trace_id="t"))
        # one that reversed from UP to DOWN for good: a loss even though DOWN paid (D36)
        s.add(m.CallRecord(slug=flipped, asset="btc", horizon="5m", window_start=WS, window_end=WS + timedelta(minutes=5),
                           outcome=None, result="VOID", final_side="DOWN", final_state="CALLED", observed_from=0.0,
                           flips=1, source="live", traded_window=True,
                           reads={"called": {"side": "UP", "frac": 0.2, "right": None},
                                  "final": {"side": "DOWN", "conf": 0.7, "flipped_from": "UP", "right": None}}))
        # one never graded at all (the 151): the log has a CALLED UP, then a LOCKED UP
        for sec, state, side in ((20, "LEAN", "UP"), (60, "CALLED", "UP"), (250, "LOCKED", "UP")):
            s.add(m.SignalEvent(slug=lost, ts=WS + timedelta(minutes=10, seconds=sec), state=state, side=side,
                                confidence=0.8, reason="", inputs={}, trace_id="t"))
        # a voided window with no call: graded VOID (no call), outcome kept
        s.add(m.CallRecord(slug=nocall, asset="btc", horizon="5m", window_start=WS, window_end=WS + timedelta(minutes=5),
                           outcome=None, result="VOID", final_side=None, final_state="NO_TRADE_NO_EDGE",
                           observed_from=0.0, flips=0, source="live", traded_window=True, reads={}))
        # the venue has no result either: left alone
        s.add(m.CallRecord(slug=unresolved, asset="btc", horizon="5m", window_start=WS,
                           window_end=WS + timedelta(minutes=5), outcome=None, result="VOID", final_side="UP",
                           final_state="CALLED", observed_from=0.0, flips=0, source="live", traded_window=True,
                           reads={"final": {"side": "UP", "right": None}}))
        s.add(_trade("rs-t1", voided, "DOWN", "VOID", True))      # closed VOID at $0: a win
        s.add(_trade("rs-t2", voided, "UP", "VOID", True))        # closed VOID at $0: a loss
        s.add(_trade("rs-t3", lost, "UP", None, False))           # still open: the Engine settles it live
        s.add(_trade("rs-t4", unresolved, "UP", "VOID", True))    # no result: stays VOID

    venue = {voided: _venue(voided, "DOWN"), flipped: _venue(flipped, "DOWN"), lost: _venue(lost, "UP"),
             nocall: _venue(nocall, "UP"), unresolved: _venue(unresolved, None)}
    asked: list[str] = []

    async def get_market(slug: str) -> UpDownMarket | None:
        asked.append(slug)
        return venue.get(slug)

    out = await resettle(get_market, WS - timedelta(hours=1), WS + timedelta(hours=3), ["5m"], pause_s=0)
    assert (out.records, out.rebuilt, out.unresolved) == (3, 1, 1)
    assert sorted((sid, pnl) for sid, _, pnl in out.trades) == [("called_edge", Decimal("-7.2000")),
                                                                 ("called_edge", Decimal("2.8000"))]
    async with session_scope() as s:
        rec = await s.get(m.CallRecord, voided)
        assert rec is not None and (rec.outcome, rec.result) == ("DOWN", "WIN")
        assert rec.reads["final"]["right"] is True and rec.reads["cp50"]["right"] is False
        rec = await s.get(m.CallRecord, flipped)
        assert rec is not None and (rec.outcome, rec.result) == ("DOWN", "LOSS")
        assert rec.reads["final"]["right"] is False and rec.reads["final"]["flipped_from"] == "UP"
        rec = await s.get(m.CallRecord, lost)
        assert rec is not None and (rec.outcome, rec.result, rec.final_side, rec.source) == ("UP", "WIN", "UP", "history")
        assert rec.reads["locked"]["right"] is True
        rec = await s.get(m.CallRecord, nocall)
        assert rec is not None and (rec.outcome, rec.result) == ("UP", "VOID")
        rec = await s.get(m.CallRecord, unresolved)
        assert rec is not None and (rec.outcome, rec.result) == (None, "VOID")
        mk = await s.get(m.Market, voided)
        assert mk is not None and mk.outcome == "DOWN" and mk.settlement_price == Decimal("46388.84")
        assert mk.price_to_beat == Decimal("46406.25")       # the venue's null doesn't erase the one we had
        t1, t2, t3, t4 = [await s.get(m.BotTrade, f"rs-t{i}") for i in (1, 2, 3, 4)]
        assert t1 is not None and (t1.outcome, t1.pnl) == ("WIN", Decimal("2.8000"))
        assert t2 is not None and (t2.outcome, t2.pnl) == ("LOSS", Decimal("-7.2000"))
        assert t3 is not None and t3.closed_at is None and t3.outcome is None
        assert t4 is not None and t4.outcome == "VOID"
    # a second run changes nothing (only the unresolved window is asked about again)
    asked.clear()
    again = await resettle(get_market, WS - timedelta(hours=1), WS + timedelta(hours=3), ["5m"], pause_s=0)
    assert (again.records, again.rebuilt, again.trades) == (0, 0, [])
    assert asked == [unresolved]
