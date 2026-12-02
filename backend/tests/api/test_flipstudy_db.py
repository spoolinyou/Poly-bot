"""The flip study against a real database (D62): the lean loader reads a recorded market (index,
books, trust test) on a read-only session, every variant is replayed, chunk results are saved and a
second run reuses them instead of loading again."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ticklock.research import flipstudy

from .test_edge_loader import _dt

DB = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_flip_study_loads_recorded_markets_and_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    step = flipstudy.CHUNK_H * 3600
    chunk_end = now - now % 3600
    chunk_end -= chunk_end % step
    t_open = chunk_end - 900                       # ends inside the newest complete chunk
    slug = f"btc-updown-5m-{t_open}"

    async def seed() -> None:
        eng = create_async_engine(DB or "")
        async with eng.begin() as conn:
            for tbl in ("book_snapshots", "feed_health", "index_ticks"):
                await conn.execute(text(f"DELETE FROM {tbl}"))
            await conn.execute(text("DELETE FROM markets WHERE slug LIKE '%-updown-%'"))
            await conn.execute(text(
                "INSERT INTO markets (slug, market_id, asset, horizon, index_symbol, window_start, window_end, "
                "price_to_beat, settlement_price, price_decimals, fee_coefficient, tick_size, min_qty, rule_status, "
                "rule_template_id, rule_reason, rules_text, status, outcome) VALUES (:s, '1', 'btc', '5m', 'X', :ws, :we, "
                "70000, 70100, 2, 0.0695, 0.01, 0.01, 'RECOGNIZED', 't', '', 'r', 'MARKET_STATUS_RESOLVED', 'UP')"),
                {"s": slug, "ws": _dt(t_open), "we": _dt(t_open + 300)})
            rng, v, ticks = random.Random(2), 70000.0, []
            for s in range(t_open - 2500, t_open + 301):
                v += rng.gauss(0, 3)
                if s >= t_open:
                    v = 70100.0                    # well above the price to beat through the window
                ticks.append({"ts": _dt(s), "v": v, "r": s * 1000})
            await conn.execute(text("INSERT INTO index_ticks (asset, ts, value, tick_count, received_ms) "
                                    "VALUES ('btc', :ts, :v, 1, :r)"), ticks)
            books = [{"s": slug, "ts": _dt(t_open + i + 0.2)} for i in range(300)]
            await conn.execute(text(
                "INSERT INTO book_snapshots (slug, ts, best_bid, best_ask, bids, asks, state) VALUES (:s, :ts, 0.6, 0.62, "
                "'[[\"0.60\", \"500\"]]'::jsonb, '[[\"0.62\", \"500\"]]'::jsonb, 'MARKET_STATE_OPEN')"), books)
            health = [{"ts": _dt(t_open - 3000 + 60 * i + 7)} for i in range(60)]
            await conn.execute(text("INSERT INTO feed_health (feed, ts, msgs, gaps, status) "
                                    "VALUES ('engine:loop', :ts, 0, 0, 'ok')"), health)
        await eng.dispose()

    asyncio.run(seed())
    monkeypatch.setenv("DATABASE_URL", DB or "")
    rep = flipstudy.main_run(str(tmp_path), days=1)
    assert rep["status"] == "ok" and rep["markets"] == 1 and rep["days"] == 1
    rows = rep["windows"]["5m"]
    assert [r["variant"] for r in rows] == [n for n, _ in flipstudy.VARIANTS]
    cur = rows[0]
    assert cur["called"] == 1 and cur["tally_win"] == 1.0 and cur["price"] == pytest.approx(0.62)
    assert json.loads((tmp_path / "flips.json").read_text())["markets"] == 1
    assert list((tmp_path / "flips-cache").rglob("*.json"))

    # a second run reuses the saved chunks: it must not need to load anything
    async def boom(*a: object, **k: object) -> list:
        raise AssertionError("should have used the saved chunk")
    monkeypatch.setattr(flipstudy, "load_chunk", boom)
    again = flipstudy.main_run(str(tmp_path), days=1)
    assert again["markets"] == 1 and again["windows"]["5m"][0]["tally_win"] == 1.0


def test_budget_cuts_a_run_short_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Conn:
        async def __aenter__(self) -> Conn:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    class Eng:
        def connect(self) -> Conn:
            return Conn()

        async def dispose(self) -> None:
            return None

    calls = []

    async def base(conn: object) -> tuple[dict, dict, int]:
        return {}, {}, 1

    async def chunk(conn: object, lo: int, hi: int) -> list:
        calls.append(lo)
        return []

    monkeypatch.setattr("ticklock.research.edge.loader.read_only_engine", lambda url=None: Eng())
    monkeypatch.setattr(flipstudy, "_base", base)
    monkeypatch.setattr(flipstudy, "load_chunk", chunk)
    rep = flipstudy.main_run(str(tmp_path), days=2, budget_s=-1)    # budget already spent
    assert calls == [] and rep["status"] == "empty"
