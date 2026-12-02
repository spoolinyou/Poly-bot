"""Paper strategy `research_edge` (D64): the research model read at its checkpoints, bought only when
its probability beats the cost by the bar, on 5-minute windows, with every risk block still applying."""

from __future__ import annotations

import dataclasses
import json
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from ticklock import strategies
from ticklock.engine.runner import Engine
from ticklock.research.edge import analysis, m1live, selftest
from ticklock.research.edge import features as fz
from ticklock.settings import Settings
from ticklock.signals.engine import Signal, State
from ticklock.strategies import EntryContext, decide
from ticklock.timeutil import now_ms
from ticklock.venue.models import Book, Level

from .test_rollover import _ctx, _mk

SPEC = next(s for s in strategies.CANDIDATES if s.id == "research_edge")


def _sig(state: State = State.LEAN, side: str = "UP") -> Signal:
    return Signal("m", state, side, 0.6, 0.6, 0.0, Decimal("0.55"), "", {})


def _read(**kw: Any) -> dict[str, Any]:
    r = {"side": "UP", "p_up": 0.70, "conf": 0.70, "cp": 0.10, "edge": 0.06, "price": 0.60, "at": now_ms(),
         "read_price": 0.60, "read_edge": 0.06}
    return {**r, **kw}


def _entry(read: dict[str, Any] | None, horizon: str = "5m", sig: Signal | None = None) -> EntryContext:
    return EntryContext(sig or _sig(), horizon, 270, 300, False, None, None, None, None, None, now_ms(), read)


def test_buys_the_models_side_when_the_edge_clears_the_bar() -> None:
    it = decide(SPEC, _entry(_read()), 0.5)
    assert it is not None and it.side == "UP" and it.p_up == 0.70 and it.edge == 0.06 and it.price == 0.60


def test_no_entry_below_the_bar_late_stale_wrong_window_or_blocked() -> None:
    assert decide(SPEC, _entry(_read(edge=0.03)), 0.5) is None
    assert decide(SPEC, _entry(_read(cp=0.5)), 0.5) is None
    assert decide(SPEC, _entry(_read(at=now_ms() - 60_000)), 0.5) is None
    assert decide(SPEC, _entry(_read(), horizon="15m"), 0.5) is None
    assert decide(SPEC, _entry(None), 0.5) is None
    assert decide(SPEC, _entry(_read(), sig=_sig(State.NO_TRADE_RISK)), 0.5) is None   # the risk filter wins
    assert decide(SPEC, _entry(_read(edge=float("nan"))), 0.5) is None
    assert decide(SPEC, _entry(_read(read_edge=0.03)), 0.5) is None          # didn't clear the bar at the read


def test_a_price_that_moved_since_the_read_is_not_bought() -> None:
    # the side got 8c cheaper after the read: the stale probability makes the edge look bigger
    assert decide(SPEC, _entry(_read(price=0.52, edge=0.14)), 0.5) is None
    assert decide(SPEC, _entry(_read(price=0.65, edge=0.01)), 0.5) is None
    assert decide(SPEC, _entry(_read(price=0.605, edge=0.055)), 0.5) is not None    # within a cent


def _model() -> dict[str, Any]:
    df = selftest.simulate(hours=12.0, book_lag_s=20)
    d = analysis.prepare(df)
    q = d[d["has_quote"]].reset_index(drop=True)
    surv = [n for n in fz.NAMES if np.isfinite(q[n].to_numpy(float)).sum() > 200][:4]
    return json.loads(json.dumps(m1live.fit_export(q, surv, 1.0, [0.0, 1.0], int(time.time()))))


async def test_the_engine_reads_the_model_once_per_checkpoint(tmp_path: Path) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    try:
        eng.markets = {}
        (tmp_path / "edge").mkdir()
        model = _model()
        (tmp_path / "edge" / m1live.MODEL_FILE).write_text(json.dumps(model))
        eng._load_m1_model()
        assert eng.m1_status == "ok"
        t0 = now_ms() - 20_000                          # 20 s into a 300 s window: just past the 5% checkpoint
        ctx = _ctx(_mk(t0))
        eng.markets = {ctx.slug: ctx}
        ctx.book = Book(ctx.slug, [Level(Decimal("0.58"), Decimal(500))], [Level(Decimal("0.62"), Decimal(500))],
                        "MARKET_STATE_OPEN", None, now_ms())
        f = dict.fromkeys(model["features"], 0.0)
        eng._research_read(ctx, f, now_ms())        # size not yet rested: no quote → no read, checkpoint kept
        assert ctx.research is None and 0.05 not in ctx.research_cps and eng.research_counts["bad_quote"] == 1
        eng.spoof.aged = lambda book, at: book   # type: ignore[method-assign]  # test book counts as rested
        eng._research_read(ctx, f, now_ms())
        r = ctx.research
        assert r is not None and r["cp"] == 0.05 and r["mid"] == 0.6
        assert r["p_up"] == round(m1live.predict(model, 0.6, 0.05, "5m", f), 4)
        first = r["at"]
        eng._research_read(ctx, f, now_ms() + 1000)          # same checkpoint: not read again
        assert ctx.research["at"] == first
        assert r["read_price"] == 0.62 and r["read_edge"] is not None
        # 15-minute windows are not read
        other = _ctx(_mk(t0))
        other.market = dataclasses.replace(other.market, horizon="15m")
        other.book = ctx.book
        eng._research_read(other, f, now_ms())
        assert other.research is None
        # a file from other code is refused and the strategy has nothing to trade on
        (tmp_path / "edge" / m1live.MODEL_FILE).write_text(json.dumps({**model, "code": "other"}))
        import os
        os.utime(tmp_path / "edge" / m1live.MODEL_FILE, (1, 1))
        eng._load_m1_model()
        assert eng.m1_model is None and eng.m1_status.startswith("model file refused") and ctx.research is None
        # a malformed file (wrong types) is refused too, and never leaves the previous model in place
        (tmp_path / "edge" / m1live.MODEL_FILE).write_text(json.dumps(model))
        os.utime(tmp_path / "edge" / m1live.MODEL_FILE, (2, 2))
        eng._load_m1_model()
        assert eng.m1_model is not None
        (tmp_path / "edge" / m1live.MODEL_FILE).write_text(json.dumps({**model, "features": [["x"]]}))
        os.utime(tmp_path / "edge" / m1live.MODEL_FILE, (3, 3))
        eng._load_m1_model()
        assert eng.m1_model is None
    finally:
        await eng.client.close()


def test_the_2c_variant_uses_its_own_bar() -> None:
    spec2 = next(s for s in strategies.CANDIDATES if s.id == "research_edge_2c")
    assert decide(spec2, _entry(_read(edge=0.03, read_edge=0.03)), 0.5) is not None
    assert decide(SPEC, _entry(_read(edge=0.03, read_edge=0.03)), 0.5) is None
    assert decide(spec2, _entry(_read(edge=0.015, read_edge=0.015)), 0.5) is None
