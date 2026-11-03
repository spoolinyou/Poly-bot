"""Feed health: latency, age, gaps and staleness for every data source.

"Stale" (hard rule, see DECISIONS D9): no new update within the feed's expected
cadence plus hard_rules.FEED_STALE_SLACK_MS (500 ms).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from ticklock import hard_rules
from ticklock.timeutil import now_ms


@dataclass
class FeedMonitor:
    name: str
    expected_interval_ms: int          # how often a healthy feed produces a new update
    required: bool = True              # required feeds halt trading when stale
    last_update_ms: int | None = None  # local time of the last new data
    last_latency_ms: float | None = None
    msgs: int = 0
    gaps: int = 0
    connected: bool = False
    _lat: deque[float] = field(default_factory=lambda: deque(maxlen=120))

    def on_update(self, exchange_ms: int | None = None, local_ms: int | None = None) -> None:
        local = local_ms if local_ms is not None else now_ms()
        if self.last_update_ms is not None:
            if local - self.last_update_ms > self.expected_interval_ms + hard_rules.FEED_STALE_SLACK_MS:
                self.gaps += 1
        self.last_update_ms = local
        self.msgs += 1
        if exchange_ms is not None:
            lat = float(local - exchange_ms)
            self.last_latency_ms = lat
            self._lat.append(lat)

    def age_ms(self, at_ms: int | None = None) -> float | None:
        if self.last_update_ms is None:
            return None
        return float((at_ms if at_ms is not None else now_ms()) - self.last_update_ms)

    def is_stale(self, at_ms: int | None = None) -> bool:
        age = self.age_ms(at_ms)
        return age is None or age > self.expected_interval_ms + hard_rules.FEED_STALE_SLACK_MS

    @property
    def p50_latency_ms(self) -> float | None:
        if not self._lat:
            return None
        s = sorted(self._lat)
        return s[len(s) // 2]

    def status(self, at_ms: int | None = None) -> str:
        if not self.connected and self.last_update_ms is None:
            return "down"
        return "stale" if self.is_stale(at_ms) else "ok"

    def snapshot(self, at_ms: int | None = None) -> dict[str, object]:
        return {
            "feed": self.name, "status": self.status(at_ms), "required": self.required,
            "age_ms": self.age_ms(at_ms), "latency_ms": self.last_latency_ms,
            "p50_latency_ms": self.p50_latency_ms, "msgs": self.msgs, "gaps": self.gaps,
            "expected_interval_ms": self.expected_interval_ms,
        }
