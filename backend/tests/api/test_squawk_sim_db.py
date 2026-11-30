"""The SquawkBot simulator against a real database: its SQL loads a trusted market's books, trades,
index and logged calls on a read-only session, and the replay trades it."""

from __future__ import annotations

import asyncio
import os
import time

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ticklock.config_schema import RuntimeSettings
from ticklock.research import squawk_sim as sim

from .test_edge_loader import _dt

DB = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_the_simulator_loads_a_trusted_market_and_trades_it() -> None:
    now = int(time.time())
    t_open = now - 3600 - now % 900
    t_close = t_open + 900
    slug = f"btc-updown-15m-{t_open}"
    bad_slug = f"eth-updown-15m-{t_open}"

    async def go() -> dict:
        eng = create_async_engine(DB or "")
        async with eng.begin() as conn:
            for tbl in ("book_snapshots", "feed_health", "venue_trades", "signal_events"):
                await conn.execute(text(f"DELETE FROM {tbl}"))
            await conn.execute(text("DELETE FROM markets WHERE slug LIKE '%-updown-%'"))
            for s, asset in ((slug, "btc"), (bad_slug, "eth")):
                await conn.execute(text(
                    "INSERT INTO markets (slug, market_id, asset, horizon, index_symbol, window_start, window_end, "
                    "price_to_beat, settlement_price, price_decimals, fee_coefficient, tick_size, min_qty, rule_status, "
                    "rule_template_id, rule_reason, rules_text, status, outcome) VALUES (:s, '1', :a, '15m', 'X', :ws, "
                    ":we, 70000, 70010, 2, 0.11, 0.01, 0.01, 'RECOGNIZED', 't', '', 'r', 'MARKET_STATUS_RESOLVED', 'UP')"),
                    {"s": s, "a": asset, "ws": _dt(t_open), "we": _dt(t_close)})
            books = [{"s": slug, "ts": _dt(t_close - 420 + i * 0.5), "b": 0.83, "a": 0.85,
                      "bids": '[["0.83", "100"]]', "asks": '[["0.85", "100"]]'} for i in range(830)]
            await conn.execute(text("INSERT INTO book_snapshots (slug, ts, best_bid, best_ask, bids, asks, state) VALUES "
                                    "(:s, :ts, :b, :a, CAST(:bids AS jsonb), CAST(:asks AS jsonb), 'MARKET_STATE_OPEN')"),
                               books)
            await conn.execute(text("INSERT INTO venue_trades (ts, slug, price, qty, taker_side) VALUES "
                                    "(:ts, :s, 0.85, 3, 'BUY')"), {"ts": _dt(t_close - 200), "s": slug})
            await conn.execute(text("INSERT INTO signal_events (ts, slug, state, side, reason, inputs, trace_id) VALUES "
                                    "(:ts, :s, 'CALLED', 'UP', '', '{}'::jsonb, 't')"), {"ts": _dt(t_close - 500), "s": slug})
            await conn.execute(text("INSERT INTO index_ticks (asset, ts, value, tick_count, received_ms) VALUES "
                                    "('btc', :ts, 70050, 60, 0) ON CONFLICT DO NOTHING"), [{"ts": _dt(t_close - 400 + i)} for i in range(300)])
            # the Engine loop sampled every minute → trusted; ETH's index feed had a bad sample → excluded
            health = [{"f": "engine:loop", "ts": _dt(t_open - 2700 + 60 * i + 7), "st": "ok"} for i in range(62)]
            health.append({"f": "index:eth", "ts": _dt(t_open + 100), "st": "stale"})
            await conn.execute(text("INSERT INTO feed_health (feed, ts, msgs, gaps, status) VALUES (:f, :ts, 0, 0, :st)"),
                               health)
        await eng.dispose()
        rs = RuntimeSettings()
        rs = rs.model_copy(update={"squawk": rs.squawk.model_copy(update={
            "m15": rs.squawk.m15.model_copy(update={"require_model_agree": True})})})
        return await sim.run(rs, days=1, database_url=DB, horizons=["15m"])

    rep = asyncio.run(go())
    assert rep["markets"] == {"listed": 2, "trusted": 1, "excluded_degraded": 1}
    assert rep["label"] == "BACKTEST" and rep["not_simulated"]
    h = rep["strategies"]["squawk_cross"]["holdout"]["headline"]
    assert h["n"] == 1 and h["net_pnl"] > 0 and h["win_ci"] is not None
    (t,) = rep["trades_holdout"]
    assert t["slug"] == slug and t["side"] == "UP" and t["exit_type"] == "RESOLVED_WIN" and t["theta"] == 0.11
