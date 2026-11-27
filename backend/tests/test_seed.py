"""Start-up seeding off the event loop (D55): same rows as before, built in small slices."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from ticklock.engine import runner
from ticklock.engine.runner import Engine
from ticklock.engine.seed import SEED_SLICE_S, SeedArrays
from ticklock.research.edge.livedata import seed_rows_from_asset
from ticklock.research.edge.series import AssetData
from ticklock.settings import Settings


def _asset(n: int = 1000) -> AssetData:
    rng = np.random.default_rng(3)
    t0 = 1_794_000_000
    mid = 100 + np.cumsum(rng.normal(0, 0.01, n))
    ex_mid = np.vstack([mid * (1 + rng.normal(0, 1e-5, n)) for _ in range(6)])
    ex_mid[5] = np.nan                                         # an exchange with no data
    ex_mid[2, 100:200] = np.nan                                # and one that drops out for a while
    ex_spread = np.where(np.isfinite(ex_mid), 2e-4, np.nan)
    index = mid.copy()
    index[50:60] = np.nan
    return AssetData("btc", t0, index, t0 + np.arange(n) + 0.3, ex_mid, ex_spread, rng.random(n), rng.random(n))


def _arrays(a: AssetData) -> SeedArrays:
    return SeedArrays(a.asset, a.t0, a.index, a.index_avail, a.ex_mid, a.ex_spread, a.buy, a.sell)


def test_slices_give_exactly_the_rows_of_the_whole_history() -> None:
    a = _asset()
    want_idx, want_spot = seed_rows_from_asset(a)
    arr = _arrays(a)
    got_idx, got_spot = [], []
    for lo in range(0, arr.n, SEED_SLICE_S):
        i, s = arr.rows(lo, min(arr.n, lo + SEED_SLICE_S))
        got_idx += i
        got_spot += s
    assert got_idx == want_idx and got_spot == want_spot


async def test_seeding_feeds_rows_in_small_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "SEED_DELAY_S", 0.0)
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    try:
        arr = _arrays(_asset(3000))
        want_idx, want_spot = arr.rows(0, arr.n)

        async def fetch() -> tuple[list[SeedArrays], list[tuple[str, str, int, str]]]:
            return [arr], [("btc", "5m", 1_794_000_000, "UP")]
        monkeypatch.setattr(eng, "_seed_fetch", fetch)
        sizes: dict[str, list[int]] = {"index": [], "spot": []}
        real = eng.live_store.on_rows
        monkeypatch.setattr(eng.live_store, "on_rows", lambda k, r: (sizes[k].append(len(r)), real(k, r)))
        await eng._seed_live_store()
        assert max(sizes["index"] + sizes["spot"]) <= 2_000
        assert sum(sizes["index"]) == len(want_idx) and sum(sizes["spot"]) == len(want_spot)
        assert eng.live_store.has_result("btc", "5m", 1_794_000_000)
        assert eng.live_store.index_at("btc", 1_794_000_000 + 10) == pytest.approx(float(arr.index[10]))
        assert eng.seed_done.is_set()
    finally:
        await eng.client.close()


async def test_the_algos_wait_for_the_seed_and_a_failed_seed_still_lets_them_run(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start-up order (D55): no ensemble round and no candle fetch until the seed is in, so they don't
    compete with the feeds' start-up and don't recompute 3 h of composite while rows pour in."""
    monkeypatch.setattr(runner, "SEED_DELAY_S", 0.0)
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    try:
        eng.ensemble_model = {"code": "x"}                  # a model is loaded
        monkeypatch.setattr(eng, "_load_ensemble_model", lambda: None)
        computed: list[int] = []
        monkeypatch.setattr(eng, "_provisional_results", lambda at: computed.append(at))
        fetched: list[str] = []
        monkeypatch.setattr(runner.asyncio, "to_thread", lambda *a, **k: fetched.append("perp"))
        await eng._ensemble()
        await eng._fetch_perp()
        assert computed == [] and fetched == []
        assert eng.ensemble_status == "loading the last 3 h of recorded data"

        async def broken() -> None:
            raise RuntimeError("database unreachable")
        monkeypatch.setattr(eng, "_seed_fetch", broken)
        await eng._seed_live_store()                        # fails, logs, and lets the algos warm up live
        assert eng.seed_done.is_set()
        await eng._ensemble()
        assert computed and eng.ensemble_status == "ok"
    finally:
        await eng.client.close()


def test_rows_carry_datetimes_like_the_recorder() -> None:
    idx, spot = _arrays(_asset(10)).rows(0, 10)
    assert isinstance(idx[0]["ts"], datetime) and idx[0]["ts"].tzinfo == UTC
    assert {r["exchange"] for r in spot} >= {"coinbase", "kraken"}
