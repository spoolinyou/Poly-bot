"""Migration 0007 regrades reversed calls in the call ledger, labels them, and can be undone."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from .conftest import BACKEND, DB, _env

ROWS = {
    # slug: (result, final_side, reads)
    "flip-win": ("WIN", "DOWN", {"called": {"side": "UP", "right": False}, "final": {"side": "DOWN", "right": True}}),
    "flip-loss": ("LOSS", "DOWN", {"called": {"side": "UP", "right": True}, "final": {"side": "DOWN", "right": False}}),
    "steady-win": ("WIN", "UP", {"called": {"side": "UP", "right": True}, "final": {"side": "UP", "right": True}}),
    "lock-only": ("WIN", "UP", {"locked": {"side": "UP", "right": True}, "final": {"side": "UP", "right": True}}),
    "called-then-locked-other": ("WIN", "DOWN", {"called": {"side": "UP", "right": False},
                                                 "locked": {"side": "DOWN", "right": True},
                                                 "final": {"side": "DOWN", "right": True}}),
    "no-call": ("VOID", None, {"cp25": {"side": "UP", "right": True}}),
    "no-right-key": ("WIN", "DOWN", {"called": {"side": "UP"}, "final": {"side": "DOWN"}}),
    "final-null": ("WIN", "DOWN", {"called": {"side": "UP"}, "final": None}),
}
NEW_ENGINE_ROW = ("LOSS", "DOWN", {"called": {"side": "UP", "right": False},
                                    "final": {"side": "DOWN", "right": False, "flipped_from": "UP"}})


def _alembic(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env={**os.environ, **_env()},  # noqa: S603
                   check=True, capture_output=True)


def _sql(stmt: str, params: Any = None, fetch: bool = False) -> Any:
    async def go() -> Any:
        eng = create_async_engine(DB or "")
        async with eng.begin() as c:
            res = await c.execute(text(stmt), params or {})
            out = res.all() if fetch else None
        await eng.dispose()
        return out
    return asyncio.run(go())


def _state() -> dict[str, tuple[str, dict[str, Any]]]:
    rows = _sql("SELECT slug, result, reads FROM call_records WHERE slug LIKE 'm7-%'", fetch=True)
    return {r[0][3:]: (r[1], r[2] if isinstance(r[2], dict) else json.loads(r[2])) for r in rows}


@pytest.mark.skipif(not DB, reason="needs TEST_DATABASE_URL")
def test_reversed_calls_are_regraded_labelled_and_restorable() -> None:
    _alembic("downgrade", "0006")
    try:
        _sql("DELETE FROM call_records WHERE slug LIKE 'm7-%'")
        now = datetime.now(UTC)
        _sql("INSERT INTO call_records (slug, asset, horizon, window_start, window_end, outcome, result, final_side, "
             "final_state, flips, reads, source, traded_window) VALUES (:slug, 'btc', '5m', :t, :t, 'DOWN', :result, "
             ":side, 'CALLED', 0, CAST(:reads AS jsonb), 'live', true)",
             [{"slug": f"m7-{k}", "t": now, "result": v[0], "side": v[1], "reads": json.dumps(v[2])}
              for k, v in ROWS.items()])
        before = _state()
        _alembic("upgrade", "0007")
        after = _state()
        # a reversed call that was graded a win is now a loss, and says so
        res, reads = after["flip-win"]
        assert res == "LOSS" and reads["final"] == {"side": "DOWN", "right": False, "flipped_from": "UP",
                                                    "right_before": True, "regraded": "D36"}
        assert reads["called"] == {"side": "UP", "right": False}              # other reads untouched
        res, reads = after["called-then-locked-other"]
        assert res == "LOSS" and reads["final"]["flipped_from"] == "UP" and reads["locked"]["right"] is True
        # already a loss: labelled only
        res, reads = after["flip-loss"]
        assert res == "LOSS" and reads["final"] == {"side": "DOWN", "right": False, "flipped_from": "UP",
                                                    "labelled": "D36"}
        res, reads = after["no-right-key"]
        assert res == "LOSS" and reads["final"]["right_before"] is None and reads["final"]["right"] is False
        # everything else is byte-for-byte what it was (a null final read is left alone)
        for k in ("steady-win", "lock-only", "no-call", "final-null"):
            assert after[k] == before[k]
        # running the statements again changes nothing (a retried deploy is safe)
        _alembic("stamp", "0006")
        _alembic("upgrade", "0007")
        assert _state() == after
        # a row the new Engine writes after the upgrade
        _sql("INSERT INTO call_records (slug, asset, horizon, window_start, window_end, outcome, result, final_side, "
             "final_state, flips, reads, source, traded_window) VALUES ('m7-new-engine', 'btc', '5m', :t, :t, 'DOWN', "
             ":result, 'DOWN', 'CALLED', 1, CAST(:reads AS jsonb), 'live', true)",
             {"t": now, "result": NEW_ENGINE_ROW[0], "reads": json.dumps(NEW_ENGINE_ROW[2])})
        # undoing restores exactly the rows the migration changed, and leaves the new one alone
        _alembic("downgrade", "0006")
        restored = _state()
        assert restored.pop("new-engine") == (NEW_ENGINE_ROW[0], NEW_ENGINE_ROW[2])
        assert restored == before
    finally:
        _sql("DELETE FROM call_records WHERE slug LIKE 'm7-%'")
        _alembic("upgrade", "head")
