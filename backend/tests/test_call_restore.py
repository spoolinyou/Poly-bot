"""A window the Engine joined late (a restart) is graded from its real first call (owner's report
2026-11-27: BTC 15 min 12:00 UTC CALLED DOWN, restart at 98.8%, LOCKED UP → was counted a win)."""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal
from typing import Any

from ticklock.engine.runner import Engine, MarketCall, MarketCtx
from ticklock.research.calls import daily_tally
from ticklock.settings import Settings
from ticklock.signals.ledger import reads_from_log
from ticklock.venue.fixtures import DEFAULT_DIR
from ticklock.venue.models import parse_book, parse_market
from ticklock.venue.rules import parse_rules

START, END = 1_795_780_800_000, 1_795_781_700_000          # 12:00 → 12:15 UTC


def _at(mmss: str) -> int:
    m, s = mmss.split(":")
    return START + (int(m) * 60 + int(s)) * 1000


# what the server logged for cpc-btc-updown-15m-2026-11-27-1200z (health check, 2026-11-27)
OWNER_LOG: list[tuple[int, str, str | None, float | None, float | None]] = [
    (_at("00:03"), "LEAN", "UP", 0.64798, 0.6), (_at("01:01"), "LEAN", "DOWN", 0.56653, 0.45),
    (_at("01:34"), "CALLED", "DOWN", 0.78588, 0.30), (_at("01:38"), "LEAN", "DOWN", 0.65886, 0.35),
    (_at("08:05"), "LEAN", "DOWN", 0.56045, 0.45)]


def test_the_owners_window_rebuilds_to_its_real_first_call() -> None:
    reads, flips, first_side, last_call = reads_from_log(OWNER_LOG, START, END, Decimal("0.0695"))
    assert reads["called"]["side"] == "DOWN" and reads["called"]["frac"] == round(94 / 900, 4)
    assert reads["lean"]["side"] == "UP" and first_side == "DOWN" and flips == 0
    assert last_call is not None and last_call["side"] == "DOWN"


def test_a_call_made_while_trading_was_paused_counts() -> None:
    log = [(_at("02:00"), "CALLED", "UP", 0.8, 0.7)]          # as logged: the call from inputs.call
    reads, _, first_side, _ = reads_from_log(log, START, END)
    assert reads["called"]["side"] == "UP" and first_side == "UP"


def _ctx() -> MarketCtx:
    raw = json.loads((DEFAULT_DIR / "markets_crypto_open.json").read_text())["markets"]
    book = parse_book(json.loads((DEFAULT_DIR / "market_book.json").read_text()), START)
    mk = dataclasses.replace(next(x for x in (parse_market(r) for r in raw) if x), window_start_ms=START, window_end_ms=END)
    return MarketCtx(mk, parse_rules(mk), MarketCall(mk.slug), book=book)


async def test_an_engine_restarted_mid_window_grades_from_the_first_call() -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    try:
        ctx = _ctx()
        # the restarted Engine: it has only seen the final LOCKED UP
        ctx.ledger.observed_from = 0.9882
        ctx.ledger.reads["locked"] = {"side": "UP", "conf": 0.97, "frac": 0.9902, "state": "LOCKED"}
        eng._restore_ledger(ctx, OWNER_LOG)
        assert ctx.ledger.reads["called"]["side"] == "DOWN" and ctx.call.first_side == "DOWN"
        assert ctx.ledger.reads["locked"]["side"] == "UP"            # its own later read is kept
        row: dict[str, Any] = ctx.ledger.row(outcome="UP", result="WIN", final_side="UP", final_state="LOCKED",
                                             final_conf=0.97, first_side=ctx.call.first_side)
        assert row["reads"]["final"]["flipped_from"] == "DOWN" and row["reads"]["final"]["right"] is False
        t = daily_tally([{**row, "slug": ctx.slug, "asset": "btc", "horizon": "15m", "window_end": "x"}])
        assert t["n"] == 1 and t["right"] == 0                       # was counted 1/1 before the fix
    finally:
        await eng.client.close()


async def test_a_window_seen_from_the_start_is_unchanged_by_its_own_log() -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures"))
    try:
        ctx = _ctx()
        ctx.ledger.reads["called"] = {"side": "DOWN", "conf": 0.78588, "frac": round(94 / 900, 4), "state": "CALLED"}
        ctx.call.first_side = "DOWN"
        before = json.dumps(ctx.ledger.reads["called"], sort_keys=True)
        eng._restore_ledger(ctx, OWNER_LOG)
        assert json.dumps(ctx.ledger.reads["called"], sort_keys=True) == before
    finally:
        await eng.client.close()
