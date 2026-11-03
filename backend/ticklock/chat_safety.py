"""Chat anti-scam and hygiene checks. Message text is untrusted: it is cleaned, checked and
stored as plain text; the dashboard renders it as text nodes, never HTML.

Blocks (message refused):
- seed phrases: 12+ consecutive BIP-39 words (wordlist: bitcoin/bips bip-0039/english.txt,
  SHA-256 2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda, verified 2026-11-03)
- private keys: 64-hex (with or without 0x), WIF, BIP-32 xprv/tprv, long base58 strings
- dangerous links: look-alike Polymarket domains, link shorteners, punycode, raw IPs,
  "claim/airdrop/connect wallet" style drainer domains
- moderator filters with action "block"
Flags (posted, sent to the report queue): "DM me"-style support scams, seed/private-key
talk, moderator filters with action "flag".
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

MAX_LEN = 2000
URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
BARE_DOMAIN_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|xyz|app|us|co|gg|me|link|site|online|top|live|finance|exchange))\b", re.I)
HEX64_RE = re.compile(r"\b(?:0x)?[0-9a-fA-F]{64}\b")
WIF_RE = re.compile(r"\b[5KL][1-9A-HJ-NP-Za-km-z]{50,51}\b")
XPRV_RE = re.compile(r"\b[xt]prv[1-9A-HJ-NP-Za-km-z]{100,}\b")
BASE58_LONG_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{80,90}\b")      # e.g. Solana secret keys
INVISIBLE = {chr(c) for c in (*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xFEFF)}

OFFICIAL_DOMAINS = {"polymarket.us", "polymarket.com", "docs.polymarket.us", "docs.polymarket.com",
                    "help.polymarket.us", "github.com", "coinbase.com", "kraken.com", "cftc.gov"}
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "rb.gy", "cutt.ly", "is.gd", "shorturl.at", "tiny.cc",
              "ow.ly", "buff.ly", "rebrand.ly", "t.ly", "s.id", "lnkd.in", "bl.ink"}
DRAINER_WORDS = ("claim", "airdrop", "connect-wallet", "connectwallet", "walletconnect", "wallet-connect", "revoke",
                 "drainer", "verify-wallet", "validate-wallet", "rectify", "dapp-fix", "giveaway", "free-usdc")
FLAG_PHRASES = re.compile(r"\b(dm me|message me privately|text me on|whatsapp|telegram me|contact support at|"
                          r"(send|share|enter|give|type|paste|verify|import|tell)( me)?( your)? (seed|recovery|secret) phrase|"
                          r"(send|share|enter|give|paste|tell)( me)?( your)? private key|double your|"
                          r"guaranteed (profit|returns)|send (me )?(usdc|usdt|btc|eth|crypto))\b", re.I)
NEGATION = re.compile(r"\b(never|don't|dont|do not|won't|will not|nobody should)\b[^.!?]{0,20}$", re.I)
HOMOGLYPHS = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "|": "l"})


@dataclass
class Verdict:
    text: str
    blocked: str | None = None                  # reason shown to the sender
    flags: list[str] = field(default_factory=list)
    links: list[dict[str, object]] = field(default_factory=list)


@lru_cache(maxsize=1)
def bip39() -> frozenset[str]:
    return frozenset((Path(__file__).parent / "data" / "bip39_english.txt").read_text().split())


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if ch not in INVISIBLE and (ch in "\n\t" or unicodedata.category(ch)[0] != "C"))
    return re.sub(r"\n{4,}", "\n\n\n", text).strip()[:MAX_LEN]


def has_seed_phrase(text: str, run: int = 12) -> bool:
    words = bip39()
    streak = 0
    for w in re.findall(r"[a-zA-Z]+", text.lower()):
        streak = streak + 1 if w in words else 0
        if streak >= run:
            return True
    return False


def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def domain_problem(host: str) -> str | None:
    host = host.lower().rstrip(".")
    if not host:
        return "malformed link"
    try:
        ipaddress.ip_address(host.strip("[]"))
        return "links to raw IP addresses aren't allowed"
    except ValueError:
        pass
    if host in OFFICIAL_DOMAINS or any(host.endswith("." + d) for d in OFFICIAL_DOMAINS):
        return None
    if "xn--" in host:
        return "look-alike (punycode) domain"
    if host in SHORTENERS:
        return "link shorteners hide where a link goes"
    labels = host.split(".")
    name = ".".join(labels[:-1])
    squashed = re.sub(r"[^a-z]", "", name.translate(HOMOGLYPHS).replace("rn", "m").replace("vv", "w"))
    tokens = [t for t in re.split(r"[.\-_]", name.translate(HOMOGLYPHS)) if t]
    if "polymarket" in squashed or "polymkt" in squashed or "polymarkt" in squashed \
            or any(_levenshtein(t, "polymarket") <= 2 for t in tokens):
        return "this isn't an official Polymarket domain"
    if any(w in host for w in DRAINER_WORDS):
        return "looks like a wallet-drainer or fake-claim site"
    return None


def check(text: str, custom: list[tuple[str, str, str]] = ()) -> Verdict:   # type: ignore[assignment]
    """custom: (kind, pattern, action) from moderator filters; kind = word | domain | regex."""
    v = Verdict(clean(text))
    t = v.text
    if not t:
        v.blocked = "Message is empty."
        return v
    if has_seed_phrase(t):
        v.blocked = "This looks like a wallet seed phrase. Never share it with anyone — staff will never ask for it."
    elif HEX64_RE.search(t) or WIF_RE.search(t) or XPRV_RE.search(t) or BASE58_LONG_RE.search(t):
        v.blocked = "This looks like a private key. Never post or share private keys."
    hosts: list[str] = []
    for url in URL_RE.findall(t):
        parts = urlsplit(url)
        host = parts.hostname or ""
        problem = domain_problem(host)
        if problem is None and host.lower() not in OFFICIAL_DOMAINS and \
                any(w in (parts.path + "?" + parts.query).lower() for w in DRAINER_WORDS):
            problem = "links to 'claim', 'airdrop' or 'connect wallet' pages are blocked"
        v.links.append({"url": url, "safe": problem is None})
        hosts.append(host.lower())
        if problem and not v.blocked:
            v.blocked = f"Link blocked: {problem}."
    for dom in BARE_DOMAIN_RE.findall(t):
        problem = domain_problem(dom)
        hosts.append(dom.lower())
        if problem and not v.blocked and dom.lower() not in OFFICIAL_DOMAINS:
            v.blocked = f"Link blocked: {problem}."
    for mt in FLAG_PHRASES.finditer(t):
        if not NEGATION.search(t[max(0, mt.start() - 40):mt.start()]):   # "never share your seed phrase" is a warning
            v.flags.append("scam_phrase")
            break
    low = t.lower()
    for kind, pattern, action in custom:
        hit = False
        if kind == "word":
            hit = re.search(rf"(?<!\w){re.escape(pattern.lower())}(?!\w)", low) is not None
        elif kind == "domain":
            p = pattern.lower().lstrip("*.")
            hit = any(h == p or h.endswith("." + p) for h in hosts)
        elif kind == "regex":
            try:
                hit = re.search(pattern, t[:MAX_LEN], re.I) is not None
            except re.error:
                hit = False
        if hit:
            if action == "block" and not v.blocked:
                v.blocked = "Message blocked by a moderator filter."
            elif action == "flag":
                v.flags.append(f"filter:{kind}")
    return v


def regex_ok(pattern: str) -> bool:
    """Reject patterns likely to cause catastrophic backtracking (nested quantifiers)."""
    if len(pattern) > 200 or re.search(r"\([^)]*[+*][^)]*\)[+*{]", pattern):
        return False
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True
