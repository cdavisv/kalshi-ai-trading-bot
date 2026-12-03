"""Read-only client for Polymarket's public data.

Polymarket settles on a public blockchain, so every account's trades,
positions and profit are public. That is what makes "follow the accounts that
have made the most" possible here; stock exchanges and Kalshi publish an
anonymous tape with no account identities, so the same cannot be done there.

Nothing in this module can place an order.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

DATA_API = "https://data-api.polymarket.com/v2"
CLOB_API = "https://clob.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"


@dataclass(frozen=True)
class LeaderboardEntry:
    wallet: str
    name: str
    pnl: float
    volume: float
    rank: int


@dataclass(frozen=True)
class Trade:
    wallet: str
    side: str  # BUY / SELL
    token_id: str
    condition_id: str
    size: float
    price: float
    ts: int
    title: str
    outcome: str
    slug: str
    tx: str

    @property
    def usd(self) -> float:
        return self.size * self.price

    @property
    def key(self) -> str:
        return f"{self.tx}:{self.token_id}:{self.side}:{self.size}:{self.price}"


@dataclass(frozen=True)
class Book:
    best_bid: Optional[float]
    best_ask: Optional[float]

    @property
    def mid(self) -> Optional[float]:
        if self.best_bid is not None and self.best_ask is not None:
            return (self.best_bid + self.best_ask) / 2.0
        return self.best_bid if self.best_bid is not None else self.best_ask


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_leaderboard(payload: Any) -> List[LeaderboardEntry]:
    out = []
    for row in (payload or {}).get("data") or []:
        wallet = str(row.get("user_id") or "").lower()
        if wallet:
            out.append(LeaderboardEntry(wallet, str(row.get("user_name") or wallet[:10]), _f(row.get("pnl")), _f(row.get("volume")), int(row.get("rank") or 0)))
    return out


def parse_trades(payload: Any) -> List[Trade]:
    out = []
    for row in (payload or {}).get("data") or []:
        side = str(row.get("side") or "").upper()
        token = str(row.get("token_id") or "")
        price, size = _f(row.get("price")), _f(row.get("size"))
        if side not in ("BUY", "SELL") or not token or size <= 0 or not (0 < price < 1):
            continue
        out.append(Trade(
            wallet=str(row.get("proxy_wallet") or "").lower(), side=side, token_id=token,
            condition_id=str(row.get("condition_id") or ""), size=size, price=price, ts=int(_f(row.get("timestamp"))),
            title=str(row.get("title") or ""), outcome=str(row.get("outcome") or ""), slug=str(row.get("slug") or ""),
            tx=str(row.get("transaction_hash") or ""),
        ))
    return out


def parse_book(payload: Any) -> Book:
    bids = [_f(level.get("price")) for level in (payload or {}).get("bids") or [] if _f(level.get("size")) > 0]
    asks = [_f(level.get("price")) for level in (payload or {}).get("asks") or [] if _f(level.get("size")) > 0]
    return Book(max(bids) if bids else None, min(asks) if asks else None)


def parse_resolution(payload: Any, token_id: str) -> Optional[float]:
    """Settlement value (0..1) of ``token_id`` if its market has closed, else None."""
    rows = payload if isinstance(payload, list) else []
    for market in rows:
        if not market.get("closed"):
            return None
        try:
            tokens = json.loads(market.get("clobTokenIds") or "[]")
            prices = json.loads(market.get("outcomePrices") or "[]")
        except (TypeError, ValueError):
            return None
        if token_id in tokens and len(prices) == len(tokens):
            value = _f(prices[tokens.index(token_id)], -1.0)
            return value if 0.0 <= value <= 1.0 else None
    return None


class PolymarketClient:
    def __init__(self, client: Optional[httpx.AsyncClient] = None, *, max_concurrency: int = 4):
        self._client = client or httpx.AsyncClient(timeout=20.0, headers={"User-Agent": "follow-agent/1.0"})
        self._sem = asyncio.Semaphore(max_concurrency)
        self.error_count = 0
        self.last_error: Optional[str] = None

    async def _get(self, url: str, params: Dict[str, Any]) -> Any:
        async with self._sem:
            for attempt in range(3):
                try:
                    resp = await self._client.get(url, params=params)
                    if resp.status_code == 429:
                        await asyncio.sleep(2.0 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except Exception as exc:
                    self.error_count += 1
                    self.last_error = f"{url}: {type(exc).__name__}: {exc}"
                    await asyncio.sleep(0.5 * (attempt + 1))
        return None

    async def leaderboard(self, period: str = "MONTH", limit: int = 50) -> List[LeaderboardEntry]:
        return parse_leaderboard(await self._get(f"{DATA_API}/leaderboard", {"timePeriod": period, "orderBy": "PNL", "limit": limit}))

    async def trades(self, wallet: str, limit: int = 500) -> List[Trade]:
        return parse_trades(await self._get(f"{DATA_API}/trades", {"user": wallet, "limit": limit}))

    async def book(self, token_id: str) -> Book:
        return parse_book(await self._get(f"{CLOB_API}/book", {"token_id": token_id}))

    async def resolution(self, token_id: str) -> Optional[float]:
        return parse_resolution(await self._get(f"{GAMMA_API}/markets", {"clob_token_ids": token_id}), token_id)

    async def close(self) -> None:
        await self._client.aclose()
