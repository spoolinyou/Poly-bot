"""The API watch (D51): slow requests and event-loop stalls become events naming the request."""

from __future__ import annotations

import time
from typing import Any

import pytest

from ticklock.api import watch


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []

    async def emit(category: str, severity: str, summary: str, **kw: Any) -> None:
        out.append((summary, kw.get("data") or {}))
    monkeypatch.setattr(watch.events, "emit", emit)
    monkeypatch.setattr(watch, "_last_slow", {})
    monkeypatch.setattr(watch, "_last_stall", 0.0)
    watch.inflight.clear()
    return out


async def test_a_slow_request_is_named_once_per_ten_minutes(emitted: list, monkeypatch: pytest.MonkeyPatch) -> None:
    watch.started(1, "GET /api/calls/summary")
    watch.inflight[1] = ("GET /api/calls/summary", time.monotonic() - 4.2)
    await watch.finished(1)
    assert emitted and "GET /api/calls/summary took 4.2 s" in emitted[0][0]
    watch.inflight[2] = ("GET /api/calls/summary", time.monotonic() - 5)
    await watch.finished(2)
    assert len(emitted) == 1                                     # rate-limited
    watch.inflight[3] = ("GET /api/auth/me", time.monotonic() - 0.1)
    await watch.finished(3)
    assert len(emitted) == 1 and not watch.inflight              # fast: nothing


async def test_a_stall_names_what_was_running(emitted: list) -> None:
    now = time.monotonic()
    watch.inflight[1] = ("GET /api/performance", now - 9.0)
    watch.inflight[2] = ("GET /api/auth/me", now - 2.0)
    data = await watch.stall_found(8.5, now)
    assert data is not None and data["stall_s"] == 8.5
    assert data["in_flight"][0].startswith("GET /api/performance")
    assert await watch.stall_found(0.4, now + 120) is None        # a short pause is not a stall
    assert await watch.stall_found(3.0, now + 1) is None          # rate-limited
