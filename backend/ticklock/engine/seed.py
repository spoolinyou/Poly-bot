"""Seeding the ensemble's live store at start-up without stalling the Engine's event loop (D55).

Measured on the server (stall watch, 2026-11-27): in a worker *thread*, reading three hours of
recorded index and spot rows and turning them into row dicts took ~280 ms of CPU in a 0.59 s
window while the event loop got 240 ms; the threads share one interpreter lock, so the loop's own
start-up work (connecting feeds) ran at half speed and stalled 0.6–1.4 s after every restart,
growing as more history was seeded.

Now the database read and the array building run in a short-lived child *process* (its own
interpreter lock, lower CPU priority) and come back as compact numpy arrays. The Engine turns them
into rows one minute of data at a time on the loop, yielding between slices, so no step holds
the loop for more than a few milliseconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast

import numpy as np

from ticklock.research.edge.livedata import SPAN_S as LIVE_SPAN_S
from ticklock.research.edge.livedata import seed_rows_from_asset
from ticklock.research.edge.series import AssetData

SEED_SLICE_S = 60             # seconds of history turned into rows per step on the loop (≤ 7 rows a second)
ASSETS = ("btc", "eth", "sol", "xrp")
Result = tuple[str, str, int, str]


@dataclass
class SeedArrays:
    """One coin's recorded history: exactly what `seed_rows_from_asset` reads, nothing computed."""

    asset: str
    t0: int
    index: np.ndarray
    index_avail: np.ndarray
    ex_mid: np.ndarray
    ex_spread: np.ndarray
    buy: np.ndarray
    sell: np.ndarray

    @property
    def n(self) -> int:
        return int(self.index.shape[0])

    def rows(self, lo: int, hi: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """(index rows, spot rows) for seconds lo … hi−1 of this history, shaped like the recorder's."""
        view = SimpleNamespace(asset=self.asset, t0=self.t0 + lo, n=hi - lo, index=self.index[lo:hi],
                               index_avail=self.index_avail[lo:hi], ex_mid=self.ex_mid[:, lo:hi],
                               ex_spread=self.ex_spread[:, lo:hi], buy=self.buy[lo:hi], sell=self.sell[lo:hi])
        return seed_rows_from_asset(cast(AssetData, view))


def fetch_seed(database_url: str, now: int) -> tuple[list[SeedArrays], list[Result]]:
    """Runs in the child process: read-only database session, arrays out."""
    with contextlib.suppress(OSError, AttributeError):
        os.nice(10)                          # the Engine's own process always comes first for a CPU
    from ticklock.research.edge import loader as edge_loader

    async def fetch() -> tuple[list[SeedArrays], list[Result]]:
        eng = edge_loader.read_only_engine(database_url)
        out: list[SeedArrays] = []
        try:
            async with eng.connect() as conn:
                for a in ASSETS:
                    d = await edge_loader.load_asset(conn, a, now - LIVE_SPAN_S + 60, now - 5)
                    out.append(SeedArrays(a, d.t0, d.index, d.index_avail, d.ex_mid, d.ex_spread, d.buy, d.sell))
                res = [(m["asset"], m["horizon"], int(m["t_close"]), m["outcome"])
                       for m in await edge_loader.list_markets(conn, now - 6 * 3600, now)]
        finally:
            await eng.dispose()
        return out, res
    return asyncio.run(fetch())


async def fetch_in_child(database_url: str, now: int) -> tuple[list[SeedArrays], list[Result]]:
    pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
    try:
        return await asyncio.get_running_loop().run_in_executor(pool, fetch_seed, database_url, now)
    finally:
        pool.shutdown(wait=False)
