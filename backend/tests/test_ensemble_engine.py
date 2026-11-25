"""The algorithm ensemble inside the Engine (DECISIONS D38): it votes on open markets from a model
file it validates, shows the vote, grades it, and its paper strategy keeps every risk block."""

from __future__ import annotations

import dataclasses
import json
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
    return json.loads(json.dumps(ensemble.fit_model(df, 0)))


def _book() -> Book:
    return Book("m", [Level(Decimal("0.60"), Decimal(500))], [Level(Decimal("0.62"), Decimal(500))],
                "MARKET_STATE_OPEN", None, now_ms())


async def test_the_engine_votes_on_open_markets_from_a_valid_model_file(tmp_path: Path, model: dict[str, Any]) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
    try:
        (tmp_path / "edge").mkdir()
        (tmp_path / "edge" / "ensemble-model.json").write_text(json.dumps(model))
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
        assert any(k.startswith("e_") for k in cur.ledger.reads)
        # a damaged file is refused and the last good model is kept
        (tmp_path / "edge" / "ensemble-model.json").write_text('{"version": 1, "algos": []}')
        import os
        os.utime(tmp_path / "edge" / "ensemble-model.json", (1, 1))
        eng._load_ensemble_model()
        assert eng.ensemble_status.startswith("model file refused") and eng.ensemble_model is not None
    finally:
        await eng.client.close()


async def test_no_model_file_means_no_vote_and_says_so(tmp_path: Path) -> None:
    eng = Engine(Settings(VENUE_MODE="fixtures", DATA_DIR=str(tmp_path)))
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
    v = {"side": "DOWN", "p_up": 0.18, "conf": 0.82, "agree": 6, "voting": 7, "edge": 0.05, "price": 0.75,
         "at": now_ms()}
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
    (_vote(agree=4), 0.2),                       # too few algos agree
    (_vote(), 0.7),                              # past half-way
    (_vote(at=now_ms() - 60_000), 0.2),          # stale vote
    (_vote(edge=None), 0.2),                     # no price to buy at
    (None, 0.2),                                 # no vote at all
])
def test_the_ensemble_strategy_keeps_its_own_bars(vote: dict[str, Any] | None, elapsed: float) -> None:
    assert decide(SPEC, _entry(_sig(), vote, elapsed), 0.5) is None


@pytest.mark.parametrize("state", [State.HALTED, State.NO_TRADE_RISK, State.WATCHING, State.FLIPPED])
def test_every_risk_block_still_stops_the_ensemble_strategy(state: State) -> None:
    assert decide(SPEC, _entry(_sig(state=state), _vote()), 0.5) is None


def test_the_ensembles_reads_are_graded_next_to_the_models() -> None:
    led = CallLedger()
    led.observe_ensemble(_vote(conf=0.62, p_up=0.38), 0.11, _book(), Decimal("0.095"), 0.75, 0.55)
    led.observe_ensemble(_vote(), 0.26, _book(), Decimal("0.095"), 0.75, 0.55)
    assert {"e_cp10", "e_lean", "e_cp25", "e_called"} <= set(led.reads)
    assert led.reads["e_called"]["frac"] == 0.26 and led.reads["e_called"]["agree"] == 6
    assert led.reads["e_cp10"]["price"] == pytest.approx(0.40)            # DOWN costs 1 - bid
    row = led.row(outcome="DOWN", result="VOID", final_side=None, final_state="WATCHING", final_conf=None)
    assert row["reads"]["e_called"]["right"] is True and row["reads"]["e_lean"]["right"] is True
    assert all(k in TYPE_LABEL for k in row["reads"])
    # a checkpoint the Engine was not watching as it passed is not backdated
    late = CallLedger()
    late.observe_ensemble(_vote(), 0.40, _book(), Decimal("0.095"), 0.75, 0.55)
    assert "e_cp10" not in late.reads and "e_cp25" not in late.reads


def test_the_strategy_is_listed_as_research_stage_and_paper_only() -> None:
    assert SPEC.params["min_agree"] == 5 and "paper" in SPEC.description
    assert dataclasses.is_dataclass(strategies.Intent)
    _ = MarketCall, MarketCtx
