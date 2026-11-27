"""Saved records written after a late start are repaired from the signal log, once (2026-11-27)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from ticklock.db import models as m
from ticklock.db.session import session_scope
from ticklock.signals.repair import repair_late_records

WS = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
SLUG = "repair-test-btc-15m"


async def test_a_late_record_gets_its_real_first_call_and_a_second_run_changes_nothing(app: Any) -> None:
    async with session_scope() as s:
        s.add(m.CallRecord(slug=SLUG, asset="btc", horizon="15m", window_start=WS, window_end=WS + timedelta(minutes=15),
                           outcome="UP", result="WIN", final_side="UP", final_state="LOCKED", observed_from=0.9882,
                           flips=0, source="live", traded_window=True,
                           reads={"locked": {"side": "UP", "conf": 0.97, "frac": 0.9902, "state": "LOCKED", "right": True},
                                  "final": {"side": "UP", "state": "LOCKED", "conf": 0.97, "right": True}}))
        for sec, state, side, conf, inputs in ((3, "LEAN", "UP", 0.648, {}), (94, "CALLED", "DOWN", 0.786, {}),
                                               (98, "NO_TRADE_RISK", "DOWN", 0.70, {"call": "CALLED"}),
                                               (485, "LEAN", "DOWN", 0.56, {})):
            s.add(m.SignalEvent(slug=SLUG, ts=WS + timedelta(seconds=sec), state=state, side=side, confidence=conf,
                                reason="", inputs=inputs, trace_id="t-repair"))
        # a record the Engine saw from the start is not touched
        s.add(m.CallRecord(slug=SLUG + "-ok", asset="btc", horizon="15m", window_start=WS,
                           window_end=WS + timedelta(minutes=15), outcome="UP", result="WIN", final_side="UP",
                           final_state="LOCKED", observed_from=0.0, flips=0, source="live", traded_window=True,
                           reads={"called": {"side": "UP", "frac": 0.2, "state": "CALLED"}}))
    async with session_scope() as s:
        assert await repair_late_records(s, WS - timedelta(days=1)) == 1
    async with session_scope() as s:
        rec = await s.get(m.CallRecord, SLUG)
        assert rec is not None
        assert rec.reads["called"]["side"] == "DOWN" and rec.reads["called"]["right"] is False
        assert rec.reads["called"]["restored"] is True
        assert rec.reads["final"]["flipped_from"] == "DOWN" and rec.reads["final"]["right"] is False
        assert rec.result == "LOSS"
        ok = (await s.execute(select(m.CallRecord).where(m.CallRecord.slug == SLUG + "-ok"))).scalar_one()
        assert ok.result == "WIN"
    async with session_scope() as s:
        assert await repair_late_records(s, WS - timedelta(days=1)) == 0
