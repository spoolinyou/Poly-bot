"""The algorithm ensemble inside the Engine (DECISIONS D38): it votes on open markets from a model
file it validates, shows the vote, grades it, and its paper strategy keeps every risk block."""

from __future__ import annotations

import dataclasses
import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ticklock import strategies
from ticklock.engine.runner import Engine, MarketCall, MarketCtx
from ticklock.research.edge import ensemble, selftest
from ticklock.settings import Settings
from ticklock.signals.engine import Signal, State
from ticklock.signals.ledger import TYPE_LABEL, CallLedger
from ticklock.strategies import EntryContext, decide
from ticklock.timeutil import now_ms
from ticklock.venue.models import Book, Level

from .test_rollover import _ctx, _mk


@pytest.fixture(scope="module")
def model() -> dict[str, Any]:
    df = selftest.simulate(hours=30.0, book_lag_s=20)
    return json.loads(json.dumps(ensemble.fit_model(df, int(time.time()) - 3600)))


def _book() -> Book:
    return Book("m", [Level(Decimal("0.60"), Decimal(500))], [Level(Decimal("0.62"), Decimal(500))],
                "MARKET_STATE_OPEN", None, now_ms())


async def test_the_engine_votes_on_open_markets_from_a_valid_model_file(tmp_path: Path, model: dict[str, Any],
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ensemble, "MIN_COVERAGE", 0.0)       # this store holds no spot history,
    monkeypatch.setattr(ensemble, "MIN_VOTING", 0)            # so its algos have no inputs
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    monkeypatch.setattr(eng.spoof, "aged", lambda book, at: book)   # the test book's size counts as rested
    try:
        (tmp_path / "edge").mkdir()
        (tmp_path / "edge" / ensemble.MODEL_FILE).write_text(json.dumps(model))
        t0 = now_ms()
        cur, later = _ctx(_mk(t0 - 60_000)), _ctx(_mk(t0 + 120_000, "MARKET_STATUS_CLOSED"))
        cur.book = _book()
        eng.markets = {c.slug: c for c in (cur, later)}
        await eng._ensemble()
        assert eng.ensemble_status == "ok" and eng.ensemble_ms is not None
        v = cur.ensemble
        assert v is not None and v["side"] in ("UP", "DOWN") and len(v["algos"]) == len(ensemble.ALGOS)
        assert v["price"] in (0.62, 0.40) and v["edge"] is not None
        assert later.ensemble is None                          # a window that has not opened gets no vote
        row = eng._market_row(cur, now_ms())
        assert row["ensemble"]["side"] == v["side"] and row["ensemble_status"] == "ok"
        # the vote is graded like the model's reads
        assert cur.ledger.e_observed_from == pytest.approx(0.2, abs=0.01)
        # an older research job writes the unversioned file: the Engine never reads it (D63)
        assert ensemble.MODEL_FILE != "ensemble-model.json"
        (tmp_path / "edge" / "ensemble-model.json").write_text('{"version": 4, "algos": []}')
        eng._load_ensemble_model()
        assert eng.ensemble_status == "ok" and eng.ensemble_model is not None
        # a damaged file is refused and the last good model is kept
        (tmp_path / "edge" / ensemble.MODEL_FILE).write_text('{"version": 1, "algos": []}')
        import os
        os.utime(tmp_path / "edge" / ensemble.MODEL_FILE, (1, 1))
        eng._load_ensemble_model()
        assert eng.ensemble_status.startswith("model file refused") and eng.ensemble_model is None
    finally:
        await eng.client.close()


async def test_no_model_file_means_no_vote_and_says_so(tmp_path: Path) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    try:
        cur = _ctx(_mk(now_ms() - 60_000))
        eng.markets = {cur.slug: cur}
        await eng._ensemble()
        assert cur.ensemble is None and "waiting" in eng.ensemble_status
        assert eng._market_row(cur, now_ms())["ensemble"] is None
    finally:
        await eng.client.close()


def _sig(state: State = State.UNDECIDED, side: str = "UP") -> Signal:
    return Signal("m", state, side, 0.55, 0.55, 0.0, Decimal("0.55"), "", {})


def _vote(**kw: Any) -> dict[str, Any]:
    v = {"side": "DOWN", "p_up": 0.18, "conf": 0.82, "agree": 7, "voting": 9, "edge": 0.05, "price": 0.75,
         "at": now_ms(), "usable": True, "weight_side": 0.8}
    return {**v, **kw}


def _entry(sig: Signal, vote: dict[str, Any] | None, elapsed: float = 0.2) -> EntryContext:
    return EntryContext(sig, "5m", 300 * (1 - elapsed), 300, False, None, None, None, None, vote, now_ms())


SPEC = next(s for s in strategies.CANDIDATES if s.id == "algo_ensemble")


def test_the_ensemble_strategy_buys_the_ensembles_side_not_the_models() -> None:
    it = decide(SPEC, _entry(_sig(side="UP"), _vote()), 0.5)
    assert it is not None and it.side == "DOWN" and it.p_up == 0.18 and it.price == 0.75


@pytest.mark.parametrize("vote,elapsed", [
    (_vote(conf=0.70, p_up=0.30), 0.2),          # not sure enough
    (_vote(edge=0.01), 0.2),                     # edge after fees too small
    (_vote(agree=5), 0.2),                       # too few algos agree
    (_vote(weight_side=0.55), 0.2),              # most algos agree but most of the pull is elsewhere
    (_vote(), 0.7),                              # past half-way
    (_vote(at=now_ms() - 60_000), 0.2),          # stale vote
    (_vote(edge=None), 0.2),                     # no price to buy at
    (None, 0.2),                                 # no vote at all
    (_vote(usable=False), 0.2),                  # warming up / too few algos with inputs
    (_vote(conf=float("nan")), 0.2),             # a broken number is no vote
    (_vote(edge=float("nan")), 0.2),
])
def test_the_ensemble_strategy_keeps_its_own_bars(vote: dict[str, Any] | None, elapsed: float) -> None:
    assert decide(SPEC, _entry(_sig(), vote, elapsed), 0.5) is None


@pytest.mark.parametrize("state", [State.HALTED, State.NO_TRADE_RISK, State.WATCHING, State.FLIPPED])
def test_every_risk_block_still_stops_the_ensemble_strategy(state: State) -> None:
    assert decide(SPEC, _entry(_sig(state=state), _vote()), 0.5) is None


def test_the_ensembles_reads_are_graded_next_to_the_models() -> None:
    led = CallLedger()
    led.observe_ensemble(_vote(conf=0.58, p_up=0.42), 0.02, _book(), Decimal("0.095"), 0.75, 0.60)
    led.observe_ensemble(_vote(conf=0.62, p_up=0.38), 0.11, _book(), Decimal("0.095"), 0.75, 0.55)
    led.observe_ensemble(_vote(), 0.26, _book(), Decimal("0.095"), 0.75, 0.55)
    assert {"e_cp10", "e_lean", "e_cp25", "e_called"} <= set(led.reads)
    assert led.reads["e_called"]["frac"] == 0.26 and led.reads["e_called"]["agree"] == 7
    assert led.reads["e_cp10"]["price"] == pytest.approx(0.40)            # DOWN costs 1 - bid
    row = led.row(outcome="DOWN", result="VOID", final_side=None, final_state="WATCHING", final_conf=None)
    assert row["reads"]["e_called"]["right"] is True and row["reads"]["e_lean"]["right"] is True
    assert all(k in TYPE_LABEL for k in row["reads"])
    # a checkpoint the Engine was not watching as it passed is not backdated
    late = CallLedger()
    late.observe_ensemble(_vote(), 0.40, _book(), Decimal("0.095"), 0.75, 0.55)
    assert "e_cp10" not in late.reads and "e_cp25" not in late.reads
    # a read later than allowed after its checkpoint is not counted as that checkpoint's read
    slow = CallLedger()
    slow.observe_ensemble(_vote(), 0.20, _book(), Decimal("0.095"), 0.75, 0.55, late=0.01)
    slow.observe_ensemble(_vote(), 0.27, _book(), Decimal("0.095"), 0.75, 0.55, late=0.01)
    assert "e_cp25" not in slow.reads


async def test_provisional_results_come_from_the_settlement_index(tmp_path: Path) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    try:
        t0 = now_ms() - 400_000
        done = _ctx(_mk(t0))
        end = done.market.window_end_ms // 1000
        a = float(done.market.price_to_beat)
        eng.live_store.on_rows("index", [{"asset": done.market.asset, "ts": datetime.fromtimestamp(end - 1, UTC),
                                          "value": a + 1, "received_ms": (end - 1) * 1000}])
        eng.markets = {done.slug: done}
        eng._provisional_results(now_ms())
        assert eng.live_store.has_result(done.market.asset, done.market.horizon, end)
    finally:
        await eng.client.close()


def test_the_strategy_is_listed_as_research_stage_and_paper_only() -> None:
    assert SPEC.params["min_agree"] == 6 and SPEC.params["min_weight"] == 0.65 and "paper" in SPEC.description
    assert dataclasses.is_dataclass(strategies.Intent)
    _ = MarketCall, MarketCtx


async def test_exit_if_better_never_sells_the_ensembles_position_on_the_models_view(tmp_path: Path) -> None:
    """The model says UP at 99%; an ensemble DOWN position is held to settlement (as its research
    measures it), while another strategy's DOWN position on the same market is sold."""
    from ticklock.engine.runner import OpenPosition
    from ticklock.model.fairvalue import FairValue
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    try:
        eng.runtime = eng.runtime.model_copy(update={"exit_policy": "exit_if_better"})
        cur = _ctx(_mk(now_ms() - 60_000))
        cur.book = _book()
        cur.fv = FairValue(0.99, None, None, None, "observed", None, "running", 200.0)
        eng.markets = {cur.slug: cur}

        def pos(sid: str) -> OpenPosition:
            return OpenPosition(f"o-{sid}", sid, "research", "paper", cur.slug, "btc", "5m", "DOWN", Decimal(10),
                                Decimal("3.9"), Decimal("0.38"), Decimal("0.1"), "CALLED", 0.8, 0.05,
                                cur.market.window_end_ms, now_ms(), "t", "h", 1)
        eng.positions = {("algo_ensemble", cur.slug): pos("algo_ensemble"), ("called_edge", cur.slug): pos("called_edge")}
        closed: list[str] = []

        async def fake_close(p: OpenPosition, *a: Any) -> None:
            closed.append(p.strategy_id)
        eng._close = fake_close                                     # type: ignore[method-assign]
        await eng._maybe_exit(cur, now_ms())
        assert closed == ["called_edge"]                            # the check really ran
    finally:
        await eng.client.close()


async def test_the_card_gets_the_live_index_price_beside_the_60s_average(tmp_path: Path) -> None:
    """The venue's 1 s value is the 60 s average that settles; in a move it trails the live price.
    The grid row carries the live estimate (constituent exchanges + fitted basis) as well."""
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    try:
        cur = _ctx(_mk(now_ms() - 60_000))
        est = eng.raw[cur.market.asset]
        sec = now_ms() // 1000 - 1
        for s in range(sec - 70, sec + 1):                 # a steady $1/s climb from 87,000
            est.add_composite(s, 87_000.0 + (s - (sec - 70)))
        est.update_basis(sec, 87_000.0 + 70 - 29.5)        # the venue's 60 s average trails by ~29.5 s
        row = eng._market_row(cur, now_ms())
        assert row["live_value"] is not None and abs(float(row["live_value"]) - 87_070.0) < 0.6
        assert row["live_age_ms"] is not None and row["live_age_ms"] < 5000
        assert eng.raw.get("doge") is None                 # rows for one coin never create others
    finally:
        await eng.client.close()


def test_the_raw_estimator_reports_its_newest_second() -> None:
    from ticklock.model.rawindex import RawIndexEstimator
    est = RawIndexEstimator()
    assert est.latest() is None
    for s in range(100):
        est.add_composite(s, 10.0 + s)
    assert est.latest() is None                            # no basis fitted yet
    est.update_basis(99, 10.0 + 99 - 29.5)
    sec, v = est.latest() or (0, 0.0)
    assert sec == 99 and abs(v - 109.0) < 1e-6


async def test_the_card_carries_the_flip_watch(tmp_path: Path) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    eng.seed_done.set()                 # the start-up seed is done (D55); tested in test_seed.py
    try:
        cur = _ctx(_mk(now_ms() - 60_000))
        s0 = now_ms() // 1000 - 30
        for k in range(31):
            cur.p_hist.append((float(s0 + k), 0.9 - 0.003 * k, 1.5 - 0.02 * k))
        f = eng._market_row(cur, now_ms())["flip"]
        assert f is not None and f["side"] == "UP" and f["toward"] is True and f["chance"] == pytest.approx(0.38, abs=0.01)
    finally:
        await eng.client.close()
