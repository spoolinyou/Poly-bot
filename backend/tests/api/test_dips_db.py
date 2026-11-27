"""The dips analysis against a real database: its SQL turns recorded books into the called side's
lowest price after each call, and it runs on a read-only session."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ticklock.research.edge import dips

from .test_edge_loader import _dt

DB = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_the_dips_job_reads_books_and_calls_and_finds_the_lowest_price(tmp_path: Path) -> None:
    now = int(time.time())
    t_open = now - 1200 - now % 300
    slug = f"btc-updown-5m-{t_open}"

    async def go() -> dict:
        eng = create_async_engine(DB or "")
        async with eng.begin() as conn:
            for tbl in ("book_snapshots", "feed_health", "call_records"):
                await conn.execute(text(f"DELETE FROM {tbl}"))
            await conn.execute(text("DELETE FROM markets WHERE slug LIKE '%-updown-%'"))
            await conn.execute(text(
                "INSERT INTO markets (slug, market_id, asset, horizon, index_symbol, window_start, window_end, "
                "price_to_beat, settlement_price, price_decimals, fee_coefficient, tick_size, min_qty, rule_status, "
                "rule_template_id, rule_reason, rules_text, status, outcome) VALUES (:s, '1', 'btc', '5m', 'X', :ws, :we, "
                "70000, 70010, 2, 0.095, 0.01, 0.01, 'RECOGNIZED', 't', '', 'r', 'MARKET_STATUS_RESOLVED', 'UP')"),
                {"s": slug, "ws": _dt(t_open), "we": _dt(t_open + 300)})
            books = []
            for i in range(300):
                ask = 0.80 if i < 200 else (0.62 if i < 210 else 0.95)
                books.append({"s": slug, "ts": _dt(t_open + i + 0.2), "b": ask - 0.02, "a": ask})
            # inside second 205 a fleeting 55c ask, then a crossed (ignored) snapshot
            books.append({"s": slug, "ts": _dt(t_open + 205.6), "b": 0.53, "a": 0.55})
            books.append({"s": slug, "ts": _dt(t_open + 205.8), "b": 0.70, "a": 0.40})
            await conn.execute(text("INSERT INTO book_snapshots (slug, ts, best_bid, best_ask, bids, asks) VALUES "
                                    "(:s, :ts, :b, :a, '[]'::jsonb, '[]'::jsonb)"), books)
            health = [{"ts": _dt(t_open - 3000 + 60 * i + 7)} for i in range(60)]
            await conn.execute(text("INSERT INTO feed_health (feed, ts, msgs, gaps, status) "
                                    "VALUES ('engine:loop', :ts, 0, 0, 'ok')"), health)
            await conn.execute(text(
                "INSERT INTO call_records (slug, asset, horizon, window_start, window_end, outcome, result, final_state, "
                "flips, reads, source, traded_window) VALUES (:s, 'btc', '5m', :ws, :we, 'UP', 'WIN', 'CALLED', 0, "
                "CAST(:r AS jsonb), 'live', true)"),
                {"s": slug, "ws": _dt(t_open), "we": _dt(t_open + 300),
                 "r": json.dumps({"cp50": {"side": "UP", "conf": 0.8, "frac": 0.5, "price": 0.80}})})
        await eng.dispose()
        return await dips.run(tmp_path, days=1, url=DB)

    rep = asyncio.run(go())
    assert rep["rows"] >= 2 and (tmp_path / "dips.json").exists()
    # one market is under the 30-call minimum, so check the per-call rows through the same SQL path
    rows = asyncio.run(_rows(slug, t_open))
    cp50 = next(r for r in rows if r["kind"] == "cp50")
    assert cp50["low"] == pytest.approx(0.55) and cp50["right"] is True


async def _rows(slug: str, t_open: int) -> list[dict]:
    from ticklock.research.edge import loader
    eng = loader.read_only_engine(DB)
    try:
        async with eng.connect() as conn:
            assert (await conn.execute(text("SHOW default_transaction_read_only"))).scalar() == "on"
            books = await dips._books(conn, [slug], t_open, t_open + 301)
        m = {"slug": slug, "asset": "btc", "horizon": "5m", "t_open": t_open, "t_close": t_open + 300,
             "outcome": "UP", "theta": 0.095}
        return dips.calls_for_market(m, {"cp50": {"side": "UP", "conf": 0.8, "frac": 0.5, "price": 0.80}}, books[slug])
    finally:
        await eng.dispose()
