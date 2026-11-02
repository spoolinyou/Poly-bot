"""Structured event log (Section 10).

Every entry has an id + permalink, time, category, severity, RECORD/FAULT label,
actor, plain-English summary, reason, code location (file:line at the deployed
commit), trace id, a simple fix and next actions. Secrets are redacted when the
entry is created, before it reaches the database, stdout or an AI bundle.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ticklock.redact import redact, redact_text
from ticklock.settings import get_settings

CATEGORIES = ("TRADE", "ORDER", "SIGNAL", "RISK", "FEED", "AUTH", "USER", "CHAT", "ADMIN", "DEPLOY", "SYSTEM")
SEVERITIES = ("INFO", "WARN", "ERROR", "CRITICAL")

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_PKG_ROOT = Path(__file__).resolve().parent.parent   # backend/

log = logging.getLogger("ticklock")


def new_id() -> str:
    """26-char time-sortable id (ULID layout: 48-bit ms time + 80 random bits)."""
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_trace_id() -> str:
    return secrets.token_hex(8)


def _caller_location(depth: int) -> str:
    frame = sys._getframe(depth)
    path = Path(frame.f_code.co_filename).resolve()
    try:
        rel = path.relative_to(_PKG_ROOT)
        rel_s = f"backend/{rel}"
    except ValueError:
        rel_s = path.name
    return f"{rel_s}:{frame.f_lineno}"


@dataclass
class EventRecord:
    category: str
    severity: str
    summary: str
    actor: str = "system"
    reason: str = ""
    label: str = "RECORD"
    trace_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    fix: str = ""
    next_actions: list[str] = field(default_factory=list)
    code_location: str = ""
    commit: str = ""
    id: str = field(default_factory=new_id)
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = self.ts
        return row

    def permalink(self) -> str:
        return f"{get_settings().public_url.rstrip('/')}/admin/logs/{self.id}"

    def code_url(self) -> str:
        s = get_settings()
        if not self.code_location or ":" not in self.code_location:
            return ""
        path, line = self.code_location.rsplit(":", 1)
        return f"{s.repo_url}/blob/{self.commit or 'main'}/{path}#L{line}"


Sink = Callable[[EventRecord], Awaitable[None] | None]
_sinks: list[Sink] = []
_known_secrets: list[str] = []


def register_sink(sink: Sink) -> None:
    _sinks.append(sink)


def clear_sinks() -> None:
    _sinks.clear()


def register_secret_values(*values: str | None) -> None:
    """Exact secret values (API keys etc.) that must never appear in any entry."""
    for v in values:
        if v and len(v) >= 6 and v not in _known_secrets:
            _known_secrets.append(v)


def build(category: str, severity: str, summary: str, *, actor: str = "system", reason: str = "",
          fault: bool | None = None, trace_id: str | None = None, data: dict[str, Any] | None = None,
          fix: str = "", next_actions: list[str] | None = None, _depth: int = 2) -> EventRecord:
    category = category.upper()
    severity = severity.upper()
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category}")
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity {severity}")
    label = "FAULT" if (fault if fault is not None else severity in ("ERROR", "CRITICAL")) else "RECORD"
    secrets_ = tuple(_known_secrets)
    return EventRecord(
        category=category, severity=severity, label=label, actor=actor,
        summary=redact_text(summary, secrets_)[:1000], reason=redact_text(reason, secrets_)[:4000],
        trace_id=trace_id, data=redact(data or {}, secrets_), fix=redact_text(fix, secrets_),
        next_actions=[redact_text(a, secrets_) for a in (next_actions or [])],
        code_location=_caller_location(_depth), commit=get_settings().git_commit,
    )


async def emit(category: str, severity: str, summary: str, **kw: Any) -> EventRecord:
    """Create, redact and fan out an event to every sink (DB, live push, stdout)."""
    rec = build(category, severity, summary, _depth=3, **kw)
    _stdout(rec)
    for sink in list(_sinks):
        try:
            res = sink(rec)
            if asyncio.iscoroutine(res):
                await res
        except Exception:  # a broken sink must never break the caller
            log.exception("event sink failed")
    return rec


def _stdout(rec: EventRecord) -> None:
    line = {"ts": rec.ts.isoformat(), "id": rec.id, "cat": rec.category, "sev": rec.severity,
            "label": rec.label, "actor": rec.actor, "msg": rec.summary, "trace": rec.trace_id,
            "at": rec.code_location}
    if rec.reason:
        line["reason"] = rec.reason
    print(json.dumps(line, default=str), file=sys.stdout, flush=True)


def configure_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
