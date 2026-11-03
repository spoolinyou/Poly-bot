"""Time helpers. All internal timestamps are integer milliseconds since the Unix
epoch (UTC). Exchange timestamps are kept next to local receive timestamps.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from datetime import UTC, datetime

NTP_EPOCH_OFFSET = 2208988800  # seconds between 1900-01-01 and 1970-01-01


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def mono_ms() -> int:
    return time.monotonic_ns() // 1_000_000


def to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def parse_iso_ms(value: str | None) -> int | None:
    """Parse an RFC 3339 timestamp (e.g. '2026-10-27T09:45:00Z') into ms."""
    if not value:
        return None
    v = value.strip().replace("Z", "+00:00")
    # Some venue fields use '2026-09-21 00:15:00+00'
    if v.endswith("+00") and not v.endswith("+00:00"):
        v = v + ":00"
    try:
        return to_ms(datetime.fromisoformat(v))
    except ValueError:
        return None


def iso(ms: int) -> str:
    return from_ms(ms).isoformat().replace("+00:00", "Z")


def ntp_offset_ms_sync(server: str = "time.aws.com", timeout: float = 2.0) -> float:
    """One SNTP query; returns (server time − local time) in ms. Raises OSError on failure."""
    packet = b"\x1b" + 47 * b"\0"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        t0 = time.time()
        sock.sendto(packet, (server, 123))
        data, _ = sock.recvfrom(48)
        t3 = time.time()
    if len(data) < 48:
        raise OSError("short NTP reply")
    secs, frac = struct.unpack("!II", data[40:48])
    t_server = secs - NTP_EPOCH_OFFSET + frac / 2**32
    # Symmetric-delay estimate: server time corresponds to the midpoint of the round trip.
    return (t_server - (t0 + t3) / 2) * 1000.0


async def ntp_offset_ms(servers: tuple[str, ...] = ("time.aws.com", "time.cloudflare.com", "pool.ntp.org")) -> float | None:
    """Best-effort clock offset in ms (median of the servers that answer)."""
    loop = asyncio.get_running_loop()
    results: list[float] = []
    for server in servers:
        try:
            results.append(await loop.run_in_executor(None, ntp_offset_ms_sync, server))
        except OSError:
            continue
    if not results:
        return None
    results.sort()
    return results[len(results) // 2]
