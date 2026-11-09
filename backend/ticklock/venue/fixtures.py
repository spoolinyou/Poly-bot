"""Offline venue: replays recorded Polymarket US responses (VENUE_MODE=fixtures).

Used by the compose smoke test and local development without network access. Only the
public gateway is served; every call to the signed API host answers 403, and the client
factory drops any signer in this mode, so no order (real or preview) can ever be sent.
Recorded windows are in the past, so the Engine discovers and stores the markets but
never finds an open window to trade (paper or otherwise).
"""

from __future__ import annotations

import copy
import json
import re
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ticklock import hard_rules

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "venue"

_FILES = ("markets_crypto_open.json", "markets_crypto_closed_updown.json", "market_by_slug.json",
          "market_book.json", "market_bbo.json", "market_settlement.json", "asset_prices_1s.json",
          "price_history.json")


class FixtureVenue:
    def __init__(self, directory: str | Path | None = None) -> None:
        self.dir = Path(directory) if directory else DEFAULT_DIR
        missing = [f for f in _FILES if not (self.dir / f).is_file()]
        if missing:
            raise FileNotFoundError(f"venue fixtures missing in {self.dir}: {', '.join(missing)}")
        self._data: dict[str, Any] = {f: json.loads((self.dir / f).read_text()) for f in _FILES}
        self.calls: deque[str] = deque(maxlen=1000)    # recent requests only (bounded)

    def _markets(self, closed: bool) -> list[dict[str, Any]]:
        key = "markets_crypto_closed_updown.json" if closed else "markets_crypto_open.json"
        return list(self._data[key].get("markets") or [])

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        path, host = url.path, url.hostname or ""
        self.calls.append(f"{request.method} {path}")
        if host in hard_rules.ALLOWED_SIGNED_HOSTS or host not in hard_rules.ALLOWED_PUBLIC_HOSTS:
            return httpx.Response(403, json={"message": "fixtures mode serves the public gateway only"})
        if request.method != "GET":
            return httpx.Response(405, json={"message": "fixtures mode is read-only"})
        q = dict(request.url.params)
        if path == "/v1/markets":
            if int(q.get("offset", "0") or 0) > 0:
                return httpx.Response(200, json={"markets": []})
            return httpx.Response(200, json={"markets": self._markets(q.get("closed") == "true")})
        if m := re.fullmatch(r"/v1/market/slug/([^/]+)", path):
            slug = m.group(1)
            for mk in self._markets(False) + self._markets(True):
                if mk.get("slug") == slug:
                    return httpx.Response(200, json={"market": mk})
            rec = self._data["market_by_slug.json"]
            if (rec.get("market") or {}).get("slug") == slug:
                return httpx.Response(200, json=rec)
            return httpx.Response(404, json={"message": "market not found"})
        if m := re.fullmatch(r"/v1/markets/([^/]+)/(book|bbo|settlement)", path):
            slug, kind = m.groups()
            if kind in ("book", "bbo"):
                # one recorded book/BBO, re-labelled with the requested market so each market gets its own
                body = copy.deepcopy(self._data[f"market_{kind}.json"])
                md = body.get("marketData")
                if isinstance(md, dict) and "marketSlug" in md:
                    md["marketSlug"] = slug
                return httpx.Response(200, json=body)
            rec = self._data["market_settlement.json"]
            if rec.get("slug") == slug:
                return httpx.Response(200, json=rec)
            return httpx.Response(200, json={"slug": slug})          # no recorded settlement: never invent one
        if path == "/v1/asset-prices/history":
            return httpx.Response(200, json=self._data["asset_prices_1s.json"])
        if path == "/v1/price-history":
            return httpx.Response(200, json=self._data["price_history.json"])
        return httpx.Response(404, json={"message": f"no fixture for {path}"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)
