"""What blocks the Engine's event loop (TODO 25: loop-lag max after restarts 199 → 717 → 1,208 ms).

The heartbeat only says *how late* the loop ran. This says *why*: every TICK_S the loop re-arms
`faulthandler.dump_traceback_later`. If the loop then doesn't come back within THRESHOLD_S, the
faulthandler's own watchdog — a C thread that needs no GIL, so it works even while a worker thread
holds the GIL in a long C call — writes every thread's stack to a scratch file. When the loop runs
again it reads that file and records one event with the stall's length and the ticklock frames of
each thread, which the health check prints. Rate-limited; nothing here can stop the Engine.
"""

from __future__ import annotations

import asyncio
import faulthandler
import logging
import re
import tempfile
import time
from collections.abc import Awaitable, Callable
from typing import Any, TextIO

log = logging.getLogger("ticklock.engine")

TICK_S = 0.1
THRESHOLD_S = 0.4          # a stall this long is recorded (the stale-feed slack is 500 ms)
EVENT_EVERY_S = 120.0      # at most one event per 2 minutes; the others are counted in it
_FRAME = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+) in (?P<fn>\S+)')
_IDLE = ("selectors.py", "threading.py", "queue.py", "concurrent/futures/thread.py", "/engine/stallwatch.py")


def parse_dump(text: str, keep: int = 8) -> list[dict[str, Any]]:
    """faulthandler's dump → [{thread, frames: ["engine/runner.py:123 fn", ...]}], most recent call first.
    Threads that are only idle (waiting in a selector, queue or lock) are left out."""
    threads: list[dict[str, Any]] = []
    for block in re.split(r"\n(?=(?:Current thread|Thread) 0x)", text.strip()):
        lines = block.strip().splitlines()
        if not lines or not lines[0].startswith(("Thread", "Current thread")):
            continue
        frames = []
        for ln in lines[1:]:
            m = _FRAME.search(ln)
            if m:
                f = m["file"]
                short = f.rsplit("/ticklock/", 1)[-1] if "/ticklock/" in f else f.rsplit("/", 1)[-1]
                frames.append((f, f"{short}:{m['line']} {m['fn']}"))
        if not frames:
            continue
        idle = all(any(f.endswith(i) for i in _IDLE) for f, _ in frames[:2])
        ours = [s for f, s in frames if "/ticklock/" in f]
        if idle and not ours:
            continue
        threads.append({"thread": lines[0].split(" (")[0], "frames": [s for _, s in frames[:keep]],
                        "ticklock": ours[:keep]})
    return threads


class StallWatch:
    def __init__(self, emit: Callable[..., Awaitable[Any]], threshold_s: float = THRESHOLD_S) -> None:
        self.emit, self.threshold_s = emit, threshold_s
        self.stalls = 0              # recorded since start
        self.worst_s = 0.0
        self._unreported = 0
        self._last_event = -1e9
        self._fh: TextIO | None = None

    def _open(self) -> TextIO:
        if self._fh is None:
            self._fh = tempfile.TemporaryFile("w+", prefix="ticklock-stall-")  # kept open for the process
        return self._fh

    def _take_dump(self) -> str:
        fh = self._open()
        fh.seek(0)
        text = fh.read()
        if text:
            fh.seek(0)
            fh.truncate()
        return text

    async def check(self, lag_s: float) -> dict[str, Any] | None:
        """After one tick: if the watchdog fired, record what was running."""
        text = self._take_dump()
        if not text:
            return None
        self.stalls += 1
        self.worst_s = max(self.worst_s, lag_s)
        threads = parse_dump(text)
        where = [t["ticklock"][0] if t["ticklock"] else t["frames"][0] for t in threads if t["frames"]]
        log.warning("Engine event loop blocked %.2f s; running: %s", lag_s, "; ".join(where) or "?")
        now = time.monotonic()
        if now - self._last_event < EVENT_EVERY_S:
            self._unreported += 1
            return None
        self._last_event = now
        data = {"stall_s": round(lag_s, 2), "threads": threads[:6], "not_reported_since_last": self._unreported,
                "stalls_since_start": self.stalls}
        self._unreported = 0
        await self.emit("SYSTEM", "WARN", f"Engine event loop blocked for {lag_s:.2f} s", fault=False, data=data)
        return data

    async def run(self) -> None:
        fh = self._open()
        loop = asyncio.get_running_loop()
        try:
            while True:
                faulthandler.dump_traceback_later(self.threshold_s, repeat=False, file=fh, exit=False)
                t0 = loop.time()
                await asyncio.sleep(TICK_S)
                lag = loop.time() - t0 - TICK_S
                faulthandler.cancel_dump_traceback_later()
                try:
                    await self.check(lag + TICK_S)
                except Exception:                    # watching must never take the Engine down
                    log.exception("stall watch")
        finally:
            faulthandler.cancel_dump_traceback_later()
