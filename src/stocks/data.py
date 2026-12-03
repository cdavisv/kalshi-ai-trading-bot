"""Market data for the stock agent.

Two providers share one interface so the agent runs the same code live and in
replay/backtest:

* ``YahooMarketData`` - free, keyless delayed-to-near-real-time quotes and
  OHLCV bars from Yahoo Finance's public chart endpoint.
* ``ReplayMarketData`` - serves pre-loaded historical bars up to a simulated
  clock, never revealing a bar before it has closed (no look-ahead).
"""

from __future__ import annotations

import asyncio
import bisect
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

import httpx
import pytz

NY = pytz.timezone("America/New_York")
MARKET_OPEN = dtime(9, 30)
MARKET_CLOSE = dtime(16, 0)

INTERVAL_SECONDS = {"1m": 60, "2m": 120, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}
# Seconds after a bar's open stamp at which it is closed and may be shown to
# strategies. Yahoo stamps daily bars at the 09:30 ET open, so a daily bar
# becomes visible 6.5h later at the 16:00 close.
VISIBLE_AFTER = {**INTERVAL_SECONDS, "1d": 23400}

# NYSE full-day holidays. Kept explicit; an unknown holiday only means the
# agent wakes up, sees no fresh bars, and idles.
_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}


@dataclass(frozen=True)
class Bar:
    ts: int  # bar open time, epoch seconds UTC
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def dt(self) -> datetime:
        return datetime.fromtimestamp(self.ts, tz=timezone.utc)


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: float
    ts: int
    prev_close: Optional[float] = None
    day_volume: Optional[float] = None
    name: Optional[str] = None


def to_ny(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY)


def is_trading_day(day) -> bool:
    return day.weekday() < 5 and day.isoformat() not in _HOLIDAYS


def is_market_open(ts: float) -> bool:
    now = to_ny(ts)
    return is_trading_day(now.date()) and MARKET_OPEN <= now.time() < MARKET_CLOSE


def session_bounds(ts: float) -> tuple[int, int]:
    """Epoch (open, close) of the regular session on the NY date containing ``ts``."""
    day = to_ny(ts).date()
    open_dt = NY.localize(datetime.combine(day, MARKET_OPEN))
    close_dt = NY.localize(datetime.combine(day, MARKET_CLOSE))
    return int(open_dt.timestamp()), int(close_dt.timestamp())


def next_market_open(ts: float) -> int:
    day = to_ny(ts).date()
    for offset in range(0, 10):
        candidate = day + timedelta(days=offset)
        if not is_trading_day(candidate):
            continue
        open_ts = int(NY.localize(datetime.combine(candidate, MARKET_OPEN)).timestamp())
        if open_ts > ts:
            return open_ts
    return int(ts) + 86400


class MarketData:
    """Interface the agent depends on."""

    async def get_bars(self, symbol: str, interval: str, lookback_bars: int) -> List[Bar]:
        raise NotImplementedError

    async def get_quote(self, symbol: str) -> Optional[Quote]:
        raise NotImplementedError

    def now(self) -> float:
        raise NotImplementedError

    async def get_quotes(self, symbols: Sequence[str]) -> Dict[str, Quote]:
        results = await asyncio.gather(*(self.get_quote(s) for s in symbols), return_exceptions=True)
        return {s: q for s, q in zip(symbols, results) if isinstance(q, Quote)}

    def session_extremes(self, symbol: str) -> Optional[tuple[float, float]]:
        """(session open, session low) when only known after the fact (daily replay)."""
        return None

    async def close(self) -> None:  # pragma: no cover - trivial
        return None


def parse_yahoo_chart(payload: dict) -> tuple[List[Bar], dict]:
    """Parse a Yahoo v8 chart response into bars + meta. Skips null rows."""
    result = ((payload or {}).get("chart") or {}).get("result") or []
    if not result:
        return [], {}
    node = result[0]
    meta = node.get("meta") or {}
    stamps = node.get("timestamp") or []
    quote = ((node.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs = quote.get("open") or [], quote.get("high") or []
    lows, closes, vols = quote.get("low") or [], quote.get("close") or [], quote.get("volume") or []
    bars: List[Bar] = []
    for i, ts in enumerate(stamps):
        try:
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        except IndexError:
            break
        if None in (o, h, l, c) or min(o, h, l, c) <= 0:
            continue
        v = vols[i] if i < len(vols) and vols[i] is not None else 0.0
        bars.append(Bar(int(ts), float(o), float(h), float(l), float(c), float(v)))
    bars.sort(key=lambda b: b.ts)
    return bars, meta


def parse_spark_quote(symbol: str, node: Optional[dict]) -> Optional[Quote]:
    """Latest non-null close from one symbol's spark series."""
    if not isinstance(node, dict):
        return None
    stamps, closes = node.get("timestamp") or [], node.get("close") or []
    for ts, close in zip(reversed(stamps), reversed(closes)):
        if close is not None and close > 0:
            return Quote(symbol, float(close), int(ts) + 60, prev_close=node.get("chartPreviousClose") or node.get("previousClose"))
    return None


class YahooMarketData(MarketData):
    """Keyless market data from Yahoo Finance with a small in-memory TTL cache."""

    BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"
    SPARK = "https://query1.finance.yahoo.com/v8/finance/spark"
    _RANGE_FOR = {"1m": "5d", "2m": "5d", "5m": "1mo", "15m": "1mo", "30m": "1mo", "1h": "3mo", "1d": "2y"}

    def __init__(self, *, max_concurrency: int = 6, ttl_seconds: float = 20.0, client: Optional[httpx.AsyncClient] = None):
        self._client = client or httpx.AsyncClient(
            timeout=15.0, headers={"User-Agent": "Mozilla/5.0 (stock-paper-agent)"}
        )
        self._sem = asyncio.Semaphore(max_concurrency)
        self._ttl = ttl_seconds
        self._cache: Dict[tuple, tuple[float, List[Bar], dict]] = {}
        self.error_count = 0
        self.last_error: Optional[str] = None

    def now(self) -> float:
        return time.time()

    async def _fetch(self, symbol: str, interval: str, rng: str) -> tuple[List[Bar], dict]:
        key = (symbol, interval, rng)
        hit = self._cache.get(key)
        ttl = self._ttl if interval != "1d" else max(self._ttl, 600.0)
        if hit and time.time() - hit[0] < ttl:
            return hit[1], hit[2]
        async with self._sem:
            for attempt in range(3):
                try:
                    resp = await self._client.get(
                        self.BASE + symbol,
                        params={"interval": interval, "range": rng, "includePrePost": "false"},
                    )
                    if resp.status_code == 429:
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    bars, meta = parse_yahoo_chart(resp.json())
                    self._cache[key] = (time.time(), bars, meta)
                    return bars, meta
                except Exception as exc:  # network / JSON errors: retry then degrade
                    self.error_count += 1
                    self.last_error = f"{symbol} {interval}: {exc}"
                    await asyncio.sleep(0.5 * (attempt + 1))
        # Serve stale data rather than nothing; callers check bar freshness.
        return (hit[1], hit[2]) if hit else ([], {})

    async def get_bars(self, symbol: str, interval: str, lookback_bars: int) -> List[Bar]:
        bars, _ = await self._fetch(symbol, interval, self._RANGE_FOR.get(interval, "1mo"))
        # Drop the still-forming bar so strategies only ever see closed bars.
        width = VISIBLE_AFTER.get(interval, 60)
        now = self.now()
        closed = [b for b in bars if b.ts + width <= now]
        return closed[-lookback_bars:]

    async def get_quote(self, symbol: str) -> Optional[Quote]:
        bars, meta = await self._fetch(symbol, "1m", "1d")
        price = meta.get("regularMarketPrice")
        ts = meta.get("regularMarketTime")
        if bars and (not ts or bars[-1].ts >= ts):
            price, ts = bars[-1].close, bars[-1].ts + 60
        if not price or not ts:
            return None
        return Quote(
            symbol=symbol,
            price=float(price),
            ts=int(ts),
            prev_close=meta.get("chartPreviousClose") or meta.get("previousClose"),
            day_volume=meta.get("regularMarketVolume"),
            name=meta.get("longName") or meta.get("shortName"),
        )

    async def get_quotes(self, symbols: Sequence[str]) -> Dict[str, Quote]:
        """Batch quotes via the multi-symbol spark endpoint; per-symbol fallback."""
        out: Dict[str, Quote] = {}
        chunks = [list(symbols[i:i + 20]) for i in range(0, len(symbols), 20)]

        async def one(chunk: List[str]) -> None:
            try:
                async with self._sem:
                    resp = await self._client.get(
                        self.SPARK, params={"symbols": ",".join(chunk), "range": "1d", "interval": "1m"}
                    )
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                self.error_count += 1
                self.last_error = f"spark: {exc}"
                payload = {}
            for sym in chunk:
                quote = parse_spark_quote(sym, payload.get(sym) if isinstance(payload, dict) else None)
                if quote is None:
                    quote = await self.get_quote(sym)
                if quote is not None:
                    out[sym] = quote

        await asyncio.gather(*(one(c) for c in chunks))
        return out

    async def fetch_history(self, symbol: str, interval: str, rng: str) -> List[Bar]:
        """Raw history for backtests (bypasses lookback trimming)."""
        bars, _ = await self._fetch(symbol, interval, rng)
        return bars

    async def close(self) -> None:
        await self._client.aclose()


class ReplayMarketData(MarketData):
    """Serves historical bars against a simulated clock with no look-ahead."""

    def __init__(self, bars: Dict[str, Dict[str, Sequence[Bar]]], names: Optional[Dict[str, str]] = None, *, daily_synthetic: bool = False):
        # daily_synthetic: there are no intraday bars, so quote the forming
        # daily bar - its open during the session, its close in the final ten
        # minutes - letting a daily backtest trade at the open and at the close.
        self._daily_synthetic = daily_synthetic
        # bars[symbol][interval] -> ascending bars
        self._bars = {s: {i: list(v) for i, v in by.items()} for s, by in bars.items()}
        self._stamps = {s: {i: [b.ts for b in v] for i, v in by.items()} for s, by in self._bars.items()}
        self._names = names or {}
        self._now = 0.0

    def set_now(self, ts: float) -> None:
        self._now = float(ts)

    def now(self) -> float:
        return self._now

    def _closed(self, symbol: str, interval: str) -> List[Bar]:
        series = self._bars.get(symbol, {}).get(interval)
        if not series:
            return []
        stamps = self._stamps[symbol][interval]
        width = VISIBLE_AFTER[interval]
        return series[: bisect.bisect_right(stamps, self._now - width)]

    async def get_bars(self, symbol: str, interval: str, lookback_bars: int) -> List[Bar]:
        return self._closed(symbol, interval)[-lookback_bars:]

    def _forming_daily(self, symbol: str) -> Optional[Bar]:
        series = self._bars.get(symbol, {}).get("1d")
        if not series:
            return None
        i = bisect.bisect_right(self._stamps[symbol]["1d"], self._now) - 1
        if i >= 0 and series[i].ts <= self._now < series[i].ts + VISIBLE_AFTER["1d"]:
            return series[i]
        return None

    def session_extremes(self, symbol: str) -> Optional[tuple[float, float]]:
        if not self._daily_synthetic:
            return None
        bar = self._forming_daily(symbol)
        if bar is not None and self._now >= bar.ts + VISIBLE_AFTER["1d"] - 600:
            return bar.open, bar.low
        return None

    async def get_quote(self, symbol: str) -> Optional[Quote]:
        if self._daily_synthetic:
            bar = self._forming_daily(symbol)
            if bar is not None:
                late = self._now >= bar.ts + VISIBLE_AFTER["1d"] - 600
                return Quote(symbol, bar.close if late else bar.open, int(self._now), name=self._names.get(symbol))
        for interval in ("1m", "5m", "15m", "1d"):
            closed = self._closed(symbol, interval)
            if closed:
                last = closed[-1]
                return Quote(symbol, last.close, last.ts + VISIBLE_AFTER[interval], name=self._names.get(symbol))
        return None

    def timeline(self, interval: str) -> List[int]:
        """Sorted union of bar-close times across symbols for ``interval``."""
        width = VISIBLE_AFTER[interval]
        stamps = set()
        for by in self._stamps.values():
            stamps.update(ts + width for ts in by.get(interval, []))
        return sorted(stamps)


# --------------------------------------------------------------------------
# Disk cache for research / backtests
# --------------------------------------------------------------------------

def default_cache_dir() -> Path:
    return Path(os.environ.get("STOCKS_CACHE_DIR", "data/stocks_cache"))


def save_bars(path: Path, bars: Iterable[Bar]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([[b.ts, b.open, b.high, b.low, b.close, b.volume] for b in bars]))


def load_bars(path: Path) -> List[Bar]:
    return [Bar(int(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in json.loads(path.read_text())]


async def download_history(
    symbols: Sequence[str],
    interval: str,
    rng: str,
    *,
    cache_dir: Optional[Path] = None,
    max_age_hours: float = 12.0,
) -> Dict[str, List[Bar]]:
    """Download (or load cached) history for many symbols."""
    cache_dir = cache_dir or default_cache_dir()
    out: Dict[str, List[Bar]] = {}
    provider = YahooMarketData(max_concurrency=4)
    try:
        async def one(sym: str) -> None:
            path = cache_dir / f"{sym}_{interval}_{rng}.json"
            if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
                out[sym] = load_bars(path)
                return
            bars = await provider.fetch_history(sym, interval, rng)
            if bars:
                save_bars(path, bars)
                out[sym] = bars

        await asyncio.gather(*(one(s) for s in symbols))
    finally:
        await provider.close()
    return out
