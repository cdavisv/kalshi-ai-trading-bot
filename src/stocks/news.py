"""Headline feed + sentiment for the stock agent.

Headlines come from Yahoo Finance's per-symbol RSS feed. Each headline gets a
score in [-1, 1] from a finance word lexicon; when an LLM scorer is supplied
(see ``llm.py``) it overrides the lexicon for the headlines it has scored.
The agent uses the recency-weighted symbol score to veto new entries on bad
news and to break ties between otherwise similar candidates.
"""

from __future__ import annotations

import asyncio
import calendar
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

import httpx

try:  # feedparser is in requirements.txt; degrade to "no news" without it
    import feedparser
except Exception:  # pragma: no cover
    feedparser = None

RSS_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline"

_POSITIVE = {
    "beat": 0.6, "beats": 0.6, "surge": 0.7, "surges": 0.7, "soar": 0.8, "soars": 0.8, "jump": 0.6, "jumps": 0.6,
    "rally": 0.5, "rallies": 0.5, "upgrade": 0.7, "upgrades": 0.7, "upgraded": 0.7, "record": 0.4, "raises": 0.5,
    "raised": 0.4, "outperform": 0.6, "bullish": 0.6, "growth": 0.3, "profit": 0.3, "gains": 0.4, "gain": 0.4,
    "strong": 0.4, "tops": 0.5, "wins": 0.4, "approval": 0.5, "approved": 0.5, "buyback": 0.5, "breakthrough": 0.5,
    "expands": 0.3, "boost": 0.4, "boosts": 0.4, "rebound": 0.4, "rebounds": 0.4, "optimism": 0.4, "exceeds": 0.5,
}
_NEGATIVE = {
    "miss": -0.6, "misses": -0.6, "plunge": -0.8, "plunges": -0.8, "tumble": -0.7, "tumbles": -0.7, "slump": -0.6,
    "slumps": -0.6, "fall": -0.4, "falls": -0.4, "drop": -0.4, "drops": -0.4, "sinks": -0.6, "downgrade": -0.7,
    "downgrades": -0.7, "downgraded": -0.7, "lawsuit": -0.5, "sued": -0.5, "probe": -0.5, "investigation": -0.5,
    "fraud": -0.9, "recall": -0.5, "layoffs": -0.4, "cuts": -0.4, "cut": -0.3, "warning": -0.5, "warns": -0.5,
    "bearish": -0.6, "weak": -0.4, "loss": -0.4, "losses": -0.4, "bankruptcy": -0.9, "default": -0.7, "selloff": -0.6,
    "underperform": -0.6, "delay": -0.3, "delays": -0.3, "halts": -0.5, "crash": -0.8, "fine": -0.3, "fined": -0.4,
    "disappoints": -0.6, "disappointing": -0.6, "slashes": -0.6, "tariff": -0.3, "tariffs": -0.3,
}
_NEGATORS = {"not", "no", "never", "without", "despite"}
_WORD = re.compile(r"[a-z']+")


def lexicon_sentiment(text: str) -> float:
    """Score a headline in [-1, 1] from finance keywords, flipping after negators."""
    words = _WORD.findall((text or "").lower())
    total, hits = 0.0, 0
    for i, word in enumerate(words):
        weight = _POSITIVE.get(word) or _NEGATIVE.get(word)
        if weight is None:
            continue
        if i > 0 and words[i - 1] in _NEGATORS:
            weight = -weight * 0.5
        total += weight
        hits += 1
    if not hits:
        return 0.0
    return max(-1.0, min(1.0, total / max(1.0, hits ** 0.5)))


@dataclass(frozen=True)
class Headline:
    symbol: str
    title: str
    link: str
    published_ts: Optional[float]
    source: str = "yahoo"


def parse_rss(symbol: str, xml_text: str) -> List[Headline]:
    if feedparser is None or not xml_text:
        return []
    feed = feedparser.parse(xml_text)
    out: List[Headline] = []
    for entry in feed.entries or []:
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        published = entry.get("published_parsed") or entry.get("updated_parsed")
        ts = float(calendar.timegm(published)) if published else None
        out.append(Headline(symbol, title, entry.get("link") or "", ts))
    return out


class NewsFeed:
    """Polls headlines for a rotating slice of symbols and stores them."""

    def __init__(self, broker, *, client: Optional[httpx.AsyncClient] = None, min_refresh_seconds: float = 900.0):
        self.broker = broker
        self._client = client or httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "Mozilla/5.0 (stock-paper-agent)"})
        self._last_fetch: Dict[str, float] = {}
        self._min_refresh = min_refresh_seconds
        self._cursor = 0

    async def fetch(self, symbol: str) -> List[Headline]:
        try:
            resp = await self._client.get(RSS_URL, params={"s": symbol, "region": "US", "lang": "en-US"})
            resp.raise_for_status()
            return parse_rss(symbol, resp.text)
        except Exception:
            return []

    def store(self, headlines: Sequence[Headline], now: float) -> int:
        """Insert unseen headlines with a lexicon score. Returns the number added."""
        added = 0
        for h in headlines:
            cur = self.broker.conn.execute(
                "INSERT OR IGNORE INTO news(symbol, title, link, source, published_ts, fetched_ts, sentiment, scorer) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (h.symbol, h.title, h.link, h.source, h.published_ts, now, lexicon_sentiment(h.title), "lexicon"),
            )
            added += cur.rowcount
        return added

    async def refresh(self, symbols: Sequence[str], priority: Sequence[str] = (), batch: int = 6) -> int:
        """Refresh up to ``batch`` stale symbols, held positions first."""
        now = time.time()
        stale = [s for s in priority if now - self._last_fetch.get(s, 0) >= self._min_refresh]
        rotation = list(symbols)
        while len(stale) < batch and rotation and self._cursor < 10_000:
            sym = rotation[self._cursor % len(rotation)]
            self._cursor += 1
            if sym not in stale and now - self._last_fetch.get(sym, 0) >= self._min_refresh:
                stale.append(sym)
            if self._cursor % len(rotation) == 0:
                break
        stale = stale[:batch]
        if not stale:
            return 0
        results = await asyncio.gather(*(self.fetch(s) for s in stale))
        added = 0
        for sym, headlines in zip(stale, results):
            self._last_fetch[sym] = now
            added += self.store(headlines, now)
        return added

    async def close(self) -> None:
        await self._client.aclose()


def symbol_sentiment(broker, symbol: str, now: float, *, window_hours: float = 48.0, half_life_hours: float = 12.0) -> float:
    """Recency-weighted mean sentiment of recent headlines (0 when there are none)."""
    rows = broker.conn.execute(
        "SELECT sentiment, COALESCE(published_ts, fetched_ts) AS ts FROM news WHERE symbol=? AND COALESCE(published_ts, fetched_ts) >= ?",
        (symbol, now - window_hours * 3600),
    ).fetchall()
    num = den = 0.0
    for row in rows:
        if row["sentiment"] is None:
            continue
        age_h = max(0.0, (now - row["ts"]) / 3600.0)
        weight = 0.5 ** (age_h / half_life_hours)
        num += weight * row["sentiment"]
        den += weight
    return num / den if den > 0 else 0.0
