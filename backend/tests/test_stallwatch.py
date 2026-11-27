"""The Engine's stall watch names the code that blocked the event loop (TODO 25, D55)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ticklock.engine import stallwatch
from ticklock.engine.stallwatch import StallWatch, parse_dump


def _block_the_loop_for_a_while() -> None:
    time.sleep(0.7)                       # stands in for heavy work run on the loop


async def _run(watch: StallWatch, then: Any) -> None:
    task = asyncio.create_task(watch.run())
    await asyncio.sleep(0.3)
    await then()
    await asyncio.sleep(0.3)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_a_blocked_loop_is_recorded_with_the_code_that_blocked_it(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: list[dict[str, Any]] = []

    async def emit(category: str, severity: str, summary: str, **kw: Any) -> None:
        seen.append({"summary": summary, **kw})
    monkeypatch.setattr(stallwatch, "EVENT_EVERY_S", 0.0)
    watch = StallWatch(emit)

    async def block() -> None:
        _block_the_loop_for_a_while()
    await _run(watch, block)
    assert watch.stalls == 1 and seen, "the stall was not recorded"
    assert seen[0]["summary"].startswith("Engine event loop blocked for")
    frames = [f for t in seen[0]["data"]["threads"] for f in t["frames"]]
    assert any("_block_the_loop_for_a_while" in f for f in frames), frames
    assert seen[0]["data"]["stall_s"] >= 0.5


async def test_a_quiet_loop_records_nothing() -> None:
    seen: list[Any] = []

    async def emit(*a: Any, **kw: Any) -> None:
        seen.append(a)

    async def idle() -> None:
        await asyncio.sleep(0.5)
    watch = StallWatch(emit)
    await _run(watch, idle)
    assert watch.stalls == 0 and seen == []


def test_parse_dump_keeps_busy_threads_and_drops_idle_ones() -> None:
    text = '''Thread 0x00007f1 (most recent call first):
  File "/usr/lib/python3.12/threading.py", line 355 in wait
  File "/usr/lib/python3.12/concurrent/futures/thread.py", line 89 in _worker

Thread 0x00007f2 (most recent call first):
  File "/app/ticklock/research/edge/livedata.py", line 410 in features_for
  File "/usr/lib/python3.12/concurrent/futures/thread.py", line 58 in run

Current thread 0x00007f3 (most recent call first):
  File "/app/ticklock/engine/runner.py", line 1200 in _publish
  File "/usr/lib/python3.12/asyncio/events.py", line 88 in _run
'''
    out = parse_dump(text)
    assert [t["ticklock"][0] for t in out] == ["research/edge/livedata.py:410 features_for", "engine/runner.py:1200 _publish"]
