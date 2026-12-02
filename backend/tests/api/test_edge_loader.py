"""Edge research against a real database: the loader's SQL returns exactly what was recorded,
the job runs end to end, and its session cannot write."""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from ticklock.research.edge import config as cfg
from ticklock.research.edge import dataset, features, loader, pipeline, synth
from ticklock.research.edge.series import AssetData, MarketData

DB = os.environ.get("TEST_DATABASE_URL")
EX = cfg.EXCHANGES[:5]


def _dt(ts: float) -> datetime:
    whole = int(ts)
    return datetime.fromtimestamp(whole, UTC) + timedelta(microseconds=round((ts - whole) * 1e6))


def _exact(a: AssetData) -> AssetData:
    """The same asset as it will come back from NUMERIC(20,8) columns: bid/ask rounded, mid rebuilt."""
    half = a.ex_spread / 2
    bid, ask = np.round(a.ex_mid * (1 - half), 6), np.round(a.ex_mid * (1 + half), 6)
    mid = (ask + bid) / 2
    mid6 = np.vstack([mid, np.full((1, a.n), np.nan)])                 # the sixth exchange has no data
    spr6 = np.vstack([(ask - bid) / mid, np.full((1, a.n), np.nan)])
    out = AssetData(a.asset, a.t0, np.round(a.index, 6), np.round(a.index_avail, 3), mid6, spr6,
                    np.round(a.buy, 6), np.round(a.sell, 6))
    out._bid, out._ask = bid, ask                                       # type: ignore[attr-defined]
    return out


async def _insert_asset(conn: Any, a: AssetData) -> None:
    idx = [{"a": a.asset, "ts": _dt(a.t0 + i), "v": float(a.index[i]), "r": round(float(a.index_avail[i]) * 1000)}
           for i in range(a.n) if np.isfinite(a.index[i])]
    await conn.execute(text("INSERT INTO index_ticks (asset, ts, value, tick_count, received_ms) "
                            "VALUES (:a, :ts, :v, 60, :r)"), idx)
    bid, ask = a._bid, a._ask                                           # type: ignore[attr-defined]
    for k, ex in enumerate(EX):
        rows = [{"e": ex, "s": a.asset, "ts": _dt(a.t0 + i), "b": float(bid[k, i]), "k": float(ask[k, i]),
                 "bv": float(a.buy[i]) if k == 0 else 0.0, "sv": float(a.sell[i]) if k == 0 else 0.0,
                 "r": (a.t0 + i) * 1000}
                for i in range(a.n) if np.isfinite(bid[k, i])]
        await conn.execute(text("INSERT INTO spot_ticks (exchange, symbol, ts, bid, ask, last, buy_vol, sell_vol, "
                                "received_ms) VALUES (:e, :s, :ts, :b, :k, :b, :bv, :sv, :r)"), rows)


async def _insert_market(conn: Any, md: MarketData) -> None:
    await conn.execute(text(
        "INSERT INTO markets (slug, market_id, asset, horizon, index_symbol, window_start, window_end, price_to_beat, "
        "settlement_price, price_decimals, fee_coefficient, tick_size, min_qty, rule_status, rule_template_id, "
        "rule_reason, rules_text, status, outcome) VALUES (:slug, '1', :asset, :hz, 'X', :ws, :we, :o, :o, 2, 0.095, "
        "0.01, 0.01, 'RECOGNIZED', 't', '', 'r', 'MARKET_STATUS_RESOLVED', :out)"),
        {"slug": md.slug, "asset": md.asset, "hz": md.horizon, "ws": _dt(md.t_open), "we": _dt(md.t_close),
         "o": md.price_to_beat, "out": md.outcome})
    books = []
    for i in range(md.book_ts.shape[0]):
        bids = [[f"{p:.2f}", repr(float(q))] for p, q in zip(md.bid_px[i], md.bid_qty[i], strict=True)]
        asks = [[f"{p:.2f}", repr(float(q))] for p, q in zip(md.ask_px[i], md.ask_qty[i], strict=True)]
        books.append({"s": md.slug, "ts": _dt(float(md.book_ts[i])), "bb": float(md.bid_px[i, 0]),
                      "ba": float(md.ask_px[i, 0]), "bids": json.dumps(bids[::-1]), "asks": json.dumps(asks)})
    await conn.execute(text("INSERT INTO book_snapshots (slug, ts, best_bid, best_ask, bids, asks) VALUES "
                            "(:s, :ts, :bb, :ba, CAST(:bids AS jsonb), CAST(:asks AS jsonb))"), books)
    trades = [{"s": md.slug, "ts": _dt(float(md.tr_ts[i])), "p": float(md.tr_px[i]), "q": float(md.tr_qty[i]),
               "side": "ORDER_SIDE_BUY" if md.tr_sign[i] > 0 else "ORDER_SIDE_SELL"} for i in range(md.tr_ts.shape[0])]
    await conn.execute(text("INSERT INTO venue_trades (ts, slug, price, qty, taker_side) "
                            "VALUES (:ts, :s, :p, :q, :side)"), trades)


def _round_market(md: MarketData) -> MarketData:
    """Timestamps to the microsecond and prices to the cent, as the database will return them."""
    md.book_ts = np.round(md.book_ts, 6)
    md.tr_ts = np.round(md.tr_ts, 6)
    md.bid_px, md.ask_px = np.round(md.bid_px, 2), np.round(md.ask_px, 2)
    md.tr_px, md.tr_qty = np.round(md.tr_px, 8), np.round(md.tr_qty, 8)
    md.price_to_beat = round(md.price_to_beat, 8)
    return md


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_edge_job_reads_the_recorded_data_exactly_and_cannot_write(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    now = int(time.time())
    t0 = now - (cfg.LOOKBACK_S + 3600 + 1500 + 3 * 900)
    t0 -= t0 % 900
    n = now - 60 - t0
    eth_raw_asset, eth_raw = synth.make_asset("eth", t0, n, rng, price=3500.0)
    btc_raw_asset, btc_raw = synth.make_asset("btc", t0, n, rng)
    eth, btc = _exact(eth_raw_asset), _exact(btc_raw_asset)
    first = t0 + cfg.LOOKBACK_S + 3600 + 1500
    first -= first % 900
    mk: dict[str, MarketData] = {}
    for a, src, raw in (("eth", eth, eth_raw), ("btc", btc, btc_raw)):
        mk[f"{a}15"] = _round_market(synth.make_market(src, raw, "15m", first, rng))
        for j in range(3):
            mk[f"{a}5_{j}"] = _round_market(synth.make_market(src, raw, "5m", first + 300 * j, rng))

    async def go() -> tuple[dict[str, Any], str]:
        eng = create_async_engine(DB or "")
        async with eng.begin() as conn:
            for tbl in ("index_ticks", "spot_ticks", "book_snapshots", "venue_trades", "feed_health", "call_records"):
                await conn.execute(text(f"DELETE FROM {tbl}"))
            await conn.execute(text("DELETE FROM markets WHERE slug LIKE '%-updown-%'"))
            await _insert_asset(conn, eth)
            await _insert_asset(conn, btc)
            for md in mk.values():
                await _insert_market(conn, md)
            health = [{"ts": _dt(t0 + 60 * i + 7)} for i in range(n // 60)]
            await conn.execute(text("INSERT INTO feed_health (feed, ts, msgs, gaps, status) "
                                    "VALUES ('engine:loop', :ts, 0, 0, 'ok')"), health)
            m0 = mk["eth5_2"]
            await conn.execute(text(
                "INSERT INTO call_records (slug, asset, horizon, window_start, window_end, outcome, result, final_state, "
                "flips, reads, source, traded_window) VALUES (:s, 'eth', '5m', :ws, :we, 'UP', 'WIN', 'CALLED', 0, "
                "CAST(:r AS jsonb), 'live', true)"),
                {"s": m0.slug, "ws": _dt(m0.t_open), "we": _dt(m0.t_close),
                 "r": json.dumps({"cp25": {"p_up": 0.61, "side": "UP"}})})
        await eng.dispose()
        rep = await pipeline.run(tmp_path, days=2, perp=False, url=DB)
        ro = loader.read_only_engine(DB)
        err = ""
        try:
            async with ro.begin() as conn:
                await conn.execute(text("DELETE FROM markets"))
        except DBAPIError as exc:
            err = str(exc)
        await ro.dispose()
        return rep, err

    rep, err = asyncio.run(go())
    df = pd.concat([pd.read_parquet(f) for f in sorted(tmp_path.glob("rows-*.parquet"))])
    assert "read-only transaction" in err                         # the job's session cannot write
    assert rep["notes"]["db_read_only"] == "on"
    assert rep["notes"]["markets_trusted"] == 8 and rep["notes"]["leak"]["columns"] == []
    assert (tmp_path / "report.md").exists() and "not enough recorded markets" in rep["status"]
    assert len(df) == 8 * len(cfg.CHECKPOINTS) * len(cfg.LAGS)

    # the third 5-minute ETH window: it has two earlier windows, a 15-minute sibling ending with it, and BTC
    md = mk["eth5_2"]
    md.prior = [(mk["eth5_0"].t_close, 1 if mk["eth5_0"].outcome == "UP" else -1),
                (mk["eth5_1"].t_close, 1 if mk["eth5_1"].outcome == "UP" else -1)]
    sib = mk["eth15"]
    lo = md.t_open - cfg.BOOK_PRE_S - 60
    keep = (sib.book_ts >= lo) & (sib.book_ts <= md.t_open + 153)
    md.sib_horizon, md.sib_price_to_beat = "15m", sib.price_to_beat
    md.sib_ts, md.sib_bid, md.sib_ask = sib.book_ts[keep], sib.bid_px[keep, 0], sib.ask_px[keep, 0]
    md.btc_price_to_beat = mk["btc5_2"].price_to_beat
    hi = md.t_open + 153
    kb, kt = (md.book_ts >= md.t_open - cfg.BOOK_PRE_S) & (md.book_ts <= hi), (md.tr_ts >= md.t_open - cfg.BOOK_PRE_S) & (md.tr_ts <= hi)
    md.book_ts, md.bid_px, md.bid_qty, md.ask_px, md.ask_qty = (md.book_ts[kb], md.bid_px[kb], md.bid_qty[kb],
                                                                md.ask_px[kb], md.ask_qty[kb])
    md.tr_ts, md.tr_px, md.tr_qty, md.tr_sign = md.tr_ts[kt], md.tr_px[kt], md.tr_qty[kt], md.tr_sign[kt]
    want = pd.DataFrame(dataset.build_rows(md, eth, btc))
    got = df[df["slug"] == md.slug].sort_values(["cp", "lag"]).reset_index(drop=True)
    want = want.sort_values(["cp", "lag"]).reset_index(drop=True)
    assert len(got) == len(want) == 16
    cols = [*dataset.QUOTE, *features.NAMES, "y_up", "x1_bid", "x1_ask"]
    bad = [c for c in cols if not np.allclose(got[c].to_numpy(float), want[c].to_numpy(float), rtol=1e-6,
                                              atol=1e-7, equal_nan=True)]
    assert bad == [], bad
    assert got[got["cp"] == 0.25]["base_model_p_up"].iloc[0] == pytest.approx(0.61)
    # rows decided before the window opened have no open value yet: empty, not guessed
    opened = got["t"] >= md.t_open
    for col in ("cu_sibling_gap", "ll_btc_pos_z", "pos_z"):
        assert np.isfinite(got.loc[opened, col]).all(), col
        assert np.isnan(got.loc[~opened, col]).all(), col
    assert (~opened).sum() == 2                       # 5% and 10% checkpoints, feature 60 s old
    # the previous window's result only counts once it is public (2 s after its close)
    known = got["t"] >= md.t_open + 2
    assert (got.loc[known, "st_prev1"] == md.prior[-1][1]).all()
    assert (got.loc[~known, "st_prev1"] == md.prior[-2][1]).all() and (~known).sum() > 0


async def test_start_up_seed_reads_the_recording_in_a_child_process() -> None:
    """D55: the Engine's seed runs in a separate process (spawn) and returns the recorded values."""
    from ticklock.engine.seed import fetch_in_child
    assert DB
    now = int(time.time())
    eng = create_async_engine(DB)
    secs = [now - 600 + k for k in range(5)]
    try:
        async with eng.begin() as conn:
            await conn.execute(text("DELETE FROM index_ticks WHERE asset = 'xrp' AND ts >= :lo"), {"lo": _dt(now - 700)})
            await conn.execute(text("INSERT INTO index_ticks (asset, ts, value, tick_count, received_ms) "
                                    "VALUES ('xrp', :ts, :v, 60, :r)"),
                               [{"ts": _dt(s), "v": 2.0 + k / 100, "r": s * 1000 + 250} for k, s in enumerate(secs)])
        arrays, _results = await fetch_in_child(DB, now)
        xrp = next(a for a in arrays if a.asset == "xrp")
        got = {xrp.t0 + i: float(xrp.index[i]) for i in range(xrp.n) if np.isfinite(xrp.index[i])}
        assert [got.get(s) for s in secs] == pytest.approx([2.0 + k / 100 for k in range(5)])
        assert {a.asset for a in arrays} == {"btc", "eth", "sol", "xrp"}
    finally:
        async with eng.begin() as conn:
            await conn.execute(text("DELETE FROM index_ticks WHERE asset = 'xrp' AND ts >= :lo"), {"lo": _dt(now - 700)})
        await eng.dispose()
