"""Performance → signal accuracy must work with a production-sized market table.

Regression: the endpoint sent every settled slug of the period as one IN (...) list. Past
32,767 slugs (30 days of 5m–1d windows for four coins plus backfill) asyncpg refuses the
query and the page got a 500 (found by the live E2E run, 2026-11-26)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from .conftest import DB, REDIS, login, make_user  # noqa: F401  (conftest skips without services)

N_MARKETS = 33_000


async def test_signal_accuracy_with_more_markets_than_one_query_can_list(client: Any) -> None:
    from sqlalchemy import insert

    from ticklock.api.state import redis
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    now = datetime.now(UTC)
    rows = [{"slug": f"scale-{i}", "market_id": str(i), "asset": "btc", "horizon": "5m", "index_symbol": "x",
             "window_start": now - timedelta(days=2, minutes=5), "window_end": now - timedelta(days=2) + timedelta(seconds=i),
             "price_decimals": 2, "tick_size": Decimal("0.01"), "min_qty": Decimal("1"), "rule_status": "RECOGNIZED",
             "rule_template_id": "t", "rules_text": "", "status": "MARKET_STATUS_RESOLVED",
             "outcome": "UP" if i % 4 else "DOWN"} for i in range(N_MARKETS)]
    async with session_scope() as s:
        for i in range(0, len(rows), 5000):
            await s.execute(insert(m.Market), rows[i:i + 5000])
        # three graded calls: right, right, wrong — plus one made after the close, which must not count
        end = now - timedelta(days=2)
        s.add_all([
            m.SignalEvent(slug="scale-1", ts=end - timedelta(minutes=1), state="CALLED", side="UP", fair_up=0.8, reason="", inputs={}, trace_id="t"),
            m.SignalEvent(slug="scale-2", ts=end - timedelta(minutes=1), state="LOCKED", side="UP", fair_up=0.97, reason="", inputs={}, trace_id="t"),
            m.SignalEvent(slug="scale-4", ts=end - timedelta(minutes=1), state="CALLED", side="UP", fair_up=0.7, reason="", inputs={}, trace_id="t"),
            m.SignalEvent(slug="scale-3", ts=end + timedelta(hours=1), state="LOCKED", side="DOWN", fair_up=0.1, reason="", inputs={}, trace_id="t"),
        ])
    for pattern in ("ticklock:rl:*", "ticklock:perf:signals:*"):     # fresh answer, not a cached one
        for key in await redis().keys(pattern):
            await redis().delete(key)
    await make_user("scale@example.com")
    await login(client, "scale@example.com")
    r = await client.get("/api/performance/signals?days=30")
    assert r.status_code == 200, r.text
    by = {x["state"]: x for x in r.json()["states"]}
    assert by["CALLED"]["n"] == 2 and by["CALLED"]["correct"] == 1     # scale-4 settled DOWN
    assert by["LOCKED"]["n"] == 1 and by["LOCKED"]["correct"] == 1     # scale-3's late call ignored
    assert r.json()["calibration"]["n"] == 3


async def test_counting_in_the_database_matches_the_old_python_count(client: Any) -> None:
    """D51: the SQL version gives the same tallies, bins and Brier score as loading every event did."""
    from collections import defaultdict

    from sqlalchemy import select

    from ticklock.api.routes.performance import CALL_STATES, compute_signal_accuracy
    from ticklock.db import models as m
    from ticklock.db.session import session_scope
    from ticklock.research import stats as rs
    now = datetime.now(UTC)
    end = now - timedelta(hours=3)
    plan = [  # slug, outcome, [(minutes before the close, state, side, fair_up)]
        ("eq-1", "UP", [(4, "LEAN", "UP", 0.62), (2, "CALLED", "UP", 0.81), (1, "LOCKED", "UP", 1.0)]),
        ("eq-2", "DOWN", [(4, "CALLED", "UP", 0.77), (1, "FLIPPED", "DOWN", 0.3)]),
        ("eq-3", "UP", [(3, "WATCHING", None, 0.5), (2, "CALLED", "DOWN", 0.2), (-5, "LOCKED", "UP", 0.99)]),
        ("eq-4", "DOWN", [(2, "LEAN", "DOWN", 0.41), (1, "NO_TRADE_RISK", None, 0.05)]),
    ]
    async with session_scope() as s:
        for k, (slug, outcome, evs) in enumerate(plan):
            s.add(m.Market(slug=slug, market_id=f"eq{k}", asset="eth", horizon="5m", index_symbol="x",
                           window_start=end - timedelta(minutes=5), window_end=end, price_decimals=2,
                           tick_size=Decimal("0.01"), min_qty=Decimal("1"), rule_status="RECOGNIZED",
                           rule_template_id="t", rules_text="", status="MARKET_STATUS_RESOLVED", outcome=outcome))
            for mins, state, side, fair in evs:
                s.add(m.SignalEvent(slug=slug, ts=end - timedelta(minutes=mins), state=state, side=side,
                                    fair_up=fair, reason="", inputs={}, trace_id="t"))
    async with session_scope() as s:
        new = await compute_signal_accuracy(s, 1)
        # the old way, on the same rows
        rows = (await s.execute(
            select(m.SignalEvent.slug, m.SignalEvent.state, m.SignalEvent.side, m.SignalEvent.fair_up, m.Market.outcome)
            .join(m.Market, m.Market.slug == m.SignalEvent.slug)
            .where(m.Market.outcome.in_(("UP", "DOWN")), m.Market.window_end >= now - timedelta(days=1),
                   m.SignalEvent.ts <= m.Market.window_end)
            .order_by(m.SignalEvent.slug, m.SignalEvent.ts.desc()))).all()
    last: dict[str, tuple[str, str | None, str]] = {}
    probs, outs = [], []
    for slug, state, side, fair, res in rows:
        if slug not in last and state in CALL_STATES:
            last[slug] = (state, side, res)
        if fair is not None:
            probs.append(float(fair))
            outs.append(1 if res == "UP" else 0)
    tally: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for state, side, res in last.values():
        if side in ("UP", "DOWN"):
            tally[state][0] += 1
            tally[state][1] += int(side == res)
    assert {x["state"]: [x["n"], x["correct"]] for x in new["states"]} == dict(tally)
    assert new["calibration"]["n"] == len(probs)
    assert new["calibration"]["brier"] == pytest.approx(rs.brier(probs, outs))
    old_bins = [(b["bin_lo"], b["n"], round(b["predicted"], 9), round(b["observed"], 9)) for b in rs.reliability(probs, outs)]
    new_bins = [(b["lo"], b["n"], round(b["predicted"], 9), round(b["observed"], 9)) for b in new["calibration"]["bins"]]
    assert new_bins == old_bins


async def test_a_warmed_answer_is_served_without_recomputing(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """D51: the background warmer stores the default answer; a viewer then never waits for the query."""
    from ticklock.api.routes import performance as perf
    from ticklock.api.state import redis
    for pattern in ("ticklock:rl:*", "ticklock:perf:signals:*"):
        for key in await redis().keys(pattern):
            await redis().delete(key)
    calls = {"n": 0}
    real = perf.compute_signal_accuracy

    async def counting(session: Any, days: int) -> dict[str, Any]:
        calls["n"] += 1
        return await real(session, days)
    monkeypatch.setattr(perf, "compute_signal_accuracy", counting)
    await perf.warm_signal_accuracy(30)
    assert calls["n"] == 1
    await make_user("warm@example.com")
    await login(client, "warm@example.com")
    r = await client.get("/api/performance/signals?days=30")
    assert r.status_code == 200 and calls["n"] == 1            # served from the warmed cache
