"""Performance → signal accuracy must work with a production-sized market table.

Regression: the endpoint sent every settled slug of the period as one IN (...) list. Past
32,767 slugs (30 days of 5m–1d windows for four coins plus backfill) asyncpg refuses the
query and the page got a 500 (found by the live E2E run, 2026-11-26)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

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
    for key in await redis().keys("ticklock:rl:*"):
        await redis().delete(key)
    await make_user("scale@example.com")
    await login(client, "scale@example.com")
    r = await client.get("/api/performance/signals?days=30")
    assert r.status_code == 200, r.text
    by = {x["state"]: x for x in r.json()["states"]}
    assert by["CALLED"]["n"] == 2 and by["CALLED"]["correct"] == 1     # scale-4 settled DOWN
    assert by["LOCKED"]["n"] == 1 and by["LOCKED"]["correct"] == 1     # scale-3's late call ignored
    assert r.json()["calibration"]["n"] == 3
