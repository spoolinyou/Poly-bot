"""Resolution-rule recognition.

TickLock trades a market only when its rules text matches a template coded here
exactly, and the parsed terms agree with the market's typed `assetPriceTerms`.
Unknown or changed text → RuleStatus.UNKNOWN → the signal engine shows NO-TRADE and
an alert is logged. (Hard rule: trade only markets with a recognized resolution rule.)

Template verified from live markets on 2026-10-27 and 2026-11-02 (BTC/ETH/SOL/XRP,
5m/15m/1h/1d windows).
"""

from __future__ import annotations

import enum
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from ticklock.timeutil import to_ms
from ticklock.venue.models import UpDownMarket

ET = ZoneInfo("America/New_York")

_UPDOWN_RE = re.compile(
    r"^This market will settle to Up if the (?P<asset>[A-Za-z][A-Za-z .-]*?) price at "
    r"(?P<t1>\d{1,2}:\d{2}[AP]M) ET on (?P<d1>[A-Z][a-z]{2} \d{1,2}, \d{4}) is greater than or equal to "
    r"the price at (?P<t0>\d{1,2}:\d{2}[AP]M) ET on (?P<d0>[A-Z][a-z]{2} \d{1,2}, \d{4})\. "
    r"Otherwise, this market will settle to Down\. "
    r"Outcome sourced from CF Benchmarks' (?P<index_name>[^()]+?) \((?P<index>[A-Z0-9_]+)\), "
    r"available at https://www\.cfbenchmarks\.com/data/indices/(?P=index)\. "
    r"The price at the beginning and at the end of the time range is determined the same way: "
    r"in the last minute before each of those two times, 60 (?P=index) prices are collected\. "
    r"The official value for that time is the simple average of these prices, rounded to the nearest "
    r"(?P<dec>\d+) decimal places?\. "
    r"Please note that this market is about the price according to CF Benchmarks' (?P=index), "
    r"not according to other sources or spot markets\.$"
)

# Statistic implied by the template above. The engine's fair-value model is coded for it.
STAT_LAST_MINUTE_MEAN = "mean_60x1s_before_boundary"


class RuleStatus(enum.StrEnum):
    RECOGNIZED = "RECOGNIZED"
    UNKNOWN = "UNKNOWN"          # text doesn't match any coded template
    MISMATCH = "MISMATCH"        # text matches but disagrees with typed terms


@dataclass(frozen=True)
class RuleSpec:
    status: RuleStatus
    template_id: str             # stable hash of the template with variables removed
    statistic: str | None = None
    index_symbol: str | None = None
    decimals: int | None = None
    tie_goes_up: bool | None = None
    open_ms: int | None = None
    close_ms: int | None = None
    reason: str = ""

    @property
    def tradeable(self) -> bool:
        return self.status is RuleStatus.RECOGNIZED


def template_id(text: str) -> str:
    """Hash of the rules text with the market-specific values blanked out."""
    norm = re.sub(r"\d{1,2}:\d{2}[AP]M", "<TIME>", text)
    norm = re.sub(r"[A-Z][a-z]{2} \d{1,2}, \d{4}", "<DATE>", norm)
    norm = re.sub(r"\b[A-Z0-9]+_RTI\b|\bBRTI\b", "<INDEX>", norm)
    norm = re.sub(r"nearest \d+ decimal", "nearest <N> decimal", norm)
    norm = re.sub(r"the [A-Za-z .-]+? price at", "the <ASSET> price at", norm)
    norm = re.sub(r"CF Benchmarks' [^()]+? \(", "CF Benchmarks' <NAME> (", norm)
    return hashlib.sha256(" ".join(norm.split()).encode()).hexdigest()[:16]


def _et_ms(t: str, d: str) -> int:
    return to_ms(datetime.strptime(f"{d} {t}", "%b %d, %Y %I:%M%p").replace(tzinfo=ET))


def parse_rules(market: UpDownMarket) -> RuleSpec:
    text = " ".join(market.rules_text.split())
    tid = template_id(text)
    m = _UPDOWN_RE.match(text)
    if not m:
        return RuleSpec(RuleStatus.UNKNOWN, tid, reason="rules text doesn't match the coded Up/Down template")
    try:
        open_ms, close_ms = _et_ms(m["t0"], m["d0"]), _et_ms(m["t1"], m["d1"])
    except ValueError:
        return RuleSpec(RuleStatus.UNKNOWN, tid, reason="couldn't read the times in the rules text")
    spec = RuleSpec(
        RuleStatus.RECOGNIZED, tid, STAT_LAST_MINUTE_MEAN, m["index"], int(m["dec"]),
        tie_goes_up=True, open_ms=open_ms, close_ms=close_ms,
    )
    problems = []
    if market.index_symbol and m["index"] != market.index_symbol:
        problems.append(f"index {m['index']} ≠ terms {market.index_symbol}")
    if int(m["dec"]) != market.price_decimals:
        problems.append(f"decimals {m['dec']} ≠ terms {market.price_decimals}")
    if open_ms != market.window_start_ms:
        problems.append("start time in text ≠ windowStart")
    if close_ms != market.window_end_ms:
        problems.append("end time in text ≠ windowEnd")
    if problems:
        return RuleSpec(RuleStatus.MISMATCH, tid, STAT_LAST_MINUTE_MEAN, m["index"], int(m["dec"]),
                        True, open_ms, close_ms, reason="; ".join(problems))
    return spec
