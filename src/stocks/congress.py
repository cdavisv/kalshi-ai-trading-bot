"""Politician stock-trade tracker for the stock agent.

Members of Congress must publicly disclose their (and their spouse's) stock
trades within 45 days under the STOCK Act. This module polls those
disclosures, stores every trade, keeps a follow list (Nancy Pelosi by
default), and measures how each member's disclosed buys have done *from the
day the public could first see them* - the only return a follower can earn.

Data source: Capitol Trades' public JSON feed, which aggregates the official
House Clerk and Senate eFD filings and links each trade back to the filing.
It is an unofficial endpoint, so every failure degrades to "no new data"
rather than stopping the agent.

What a follower should know (shown on the dashboard too): disclosures arrive
days to weeks after the trade, amounts are reported as ranges, and research
on post-2012 disclosures finds little reliable edge from copying them. That
is why the ``congress`` sleeve trades in the paper-only trial book until its
own record says otherwise.
"""

from __future__ import annotations

import calendar
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import httpx

from src.stocks import indicators as ind

BASE_URL = "https://bff.capitoltrades.com"
DEFAULT_FOLLOW = ("P000197",)  # Nancy Pelosi (bioguide id)
TRADABLE_ASSET_TYPES = {"stock", "etf", "adr", "reit"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS congress_trades (
    tx_id INTEGER PRIMARY KEY,
    politician_id TEXT NOT NULL,
    politician TEXT NOT NULL,
    party TEXT,
    chamber TEXT,
    state TEXT,
    symbol TEXT,
    issuer TEXT,
    asset_type TEXT,
    side TEXT NOT NULL,
    tx_date TEXT,
    filed_date TEXT,
    published_ts REAL,
    value REAL,
    price REAL,
    owner TEXT,
    filing_url TEXT,
    reporting_gap INTEGER,
    first_seen_ts REAL NOT NULL,
    excess_return REAL,
    scored_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_congress_trades_pub ON congress_trades(published_ts);
CREATE INDEX IF NOT EXISTS idx_congress_trades_member ON congress_trades(politician_id, published_ts);
CREATE INDEX IF NOT EXISTS idx_congress_trades_symbol ON congress_trades(symbol, published_ts);
"""


@dataclass(frozen=True)
class CongressTrade:
    tx_id: int
    politician_id: str
    politician: str
    party: str
    chamber: str
    state: str
    symbol: Optional[str]      # tradable US ticker, or None (bonds, funds, private assets)
    issuer: str
    asset_type: str
    side: str                  # buy | sell | exchange | receive
    tx_date: Optional[str]
    filed_date: Optional[str]
    published_ts: Optional[float]
    value: Optional[float]     # midpoint of the disclosed dollar range
    price: Optional[float]
    owner: str
    filing_url: str
    reporting_gap: Optional[int]


def _iso_to_ts(value: Any) -> Optional[float]:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def normalize_symbol(raw: Any, asset_type: str) -> Optional[str]:
    """``NVDA:US`` -> ``NVDA``; anything that is not a US-listed share -> None."""
    text = str(raw or "").strip().upper()
    if not text.endswith(":US") or asset_type not in TRADABLE_ASSET_TYPES:
        return None
    symbol = text[:-3].replace("/", "-").replace(".", "-")
    return symbol if symbol and len(symbol) <= 8 and symbol.replace("-", "").isalnum() else None


def parse_trade(raw: Mapping[str, Any]) -> Optional[CongressTrade]:
    """One Capitol Trades record -> ``CongressTrade`` (None if unusable)."""
    try:
        tx_id = int(raw["_txId"])
        politician_id = str(raw["_politicianId"])
    except (KeyError, TypeError, ValueError):
        return None
    pol = raw.get("politician") or {}
    issuer = raw.get("issuer") or {}
    asset = raw.get("asset") or {}
    asset_type = str(asset.get("assetType") or "").lower()
    first = str(pol.get("nickname") or pol.get("firstName") or "").strip()
    name = f"{first} {str(pol.get('lastName') or '').strip()}".strip() or politician_id
    gap = raw.get("reportingGap")
    return CongressTrade(
        tx_id=tx_id,
        politician_id=politician_id,
        politician=name,
        party=str(pol.get("party") or ""),
        chamber=str(raw.get("chamber") or pol.get("chamber") or ""),
        state=str(pol.get("_stateId") or "").upper(),
        symbol=normalize_symbol(issuer.get("issuerTicker") or asset.get("assetTicker"), asset_type),
        issuer=str(issuer.get("issuerName") or ""),
        asset_type=asset_type,
        side=str(raw.get("txType") or "").lower(),
        tx_date=str(raw.get("txDate") or "") or None,
        filed_date=str(raw.get("filingDate") or "") or None,
        published_ts=_iso_to_ts(raw.get("pubDate")),
        value=_num(raw.get("value")),
        price=_num(raw.get("price")),
        owner=str(raw.get("owner") or ""),
        filing_url=str(raw.get("filingURL") or ""),
        reporting_gap=int(gap) if isinstance(gap, (int, float)) else None,
    )


class CapitolTradesClient:
    """Read-only client for the public disclosure feed."""

    def __init__(self, *, client: Optional[httpx.AsyncClient] = None, base_url: str = BASE_URL):
        self._client = client or httpx.AsyncClient(timeout=20.0, headers={"User-Agent": "Mozilla/5.0 (stock-paper-agent)"})
        self._base = base_url.rstrip("/")

    async def fetch_trades(self, *, page: int = 1, page_size: int = 100, politician_id: Optional[str] = None) -> Tuple[List[CongressTrade], int]:
        """Newest-first page of trades. Returns (trades, total_pages)."""
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if politician_id:
            params["politician"] = politician_id
        resp = await self._client.get(f"{self._base}/trades", params=params)
        resp.raise_for_status()
        payload = resp.json()
        trades = [t for t in (parse_trade(r) for r in payload.get("data") or []) if t is not None]
        total_pages = int(((payload.get("meta") or {}).get("paging") or {}).get("totalPages") or 1)
        return trades, total_pages

    async def close(self) -> None:
        await self._client.aclose()


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def is_bioguide_id(text: str) -> bool:
    """Bioguide ids are one letter and six digits (P000197)."""
    text = text.strip()
    return len(text) == 7 and text[0].isalpha() and text[1:].isdigit()


def has_data(conn: sqlite3.Connection) -> bool:
    try:
        return conn.execute("SELECT 1 FROM congress_trades LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:
        return False


def follow_from_env() -> List[str]:
    raw = os.environ.get("CONGRESS_FOLLOW", "")
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return names or list(DEFAULT_FOLLOW)


def describe_value(value: Optional[float]) -> str:
    if not value:
        return "an undisclosed amount"
    if value >= 1_000_000:
        return f"about ${value / 1_000_000:.1f}M"
    return f"about ${value / 1000:.0f}K"


class CongressTracker:
    """Polls disclosures into the stock agent's database and scores members."""

    FOLLOW_KEY = "congress_follow"
    UNFOLLOW_KEY = "congress_unfollowed"
    STATUS_KEY = "congress_status"
    COMPLETE_KEY = "congress_feed_complete"

    def __init__(
        self,
        broker,
        *,
        client: Optional[CapitolTradesClient] = None,
        poll_seconds: float = 1800.0,
        backfill_pages: int = 10,
        refresh_pages: int = 3,
        catchup_pages: int = 50,
        announce_days: float = 14.0,
        score_seconds: float = 86400.0,
        auto_follow_top: int = 3,
        min_scored_buys: int = 8,
    ):
        self.broker = broker
        self.conn: sqlite3.Connection = broker.conn
        self.client = client or CapitolTradesClient()
        self.poll_seconds = poll_seconds
        self.backfill_pages = backfill_pages
        self.refresh_pages = refresh_pages
        # Routine polls stop at the first known trade; this only bounds a long catch-up.
        self.catchup_pages = max(catchup_pages, refresh_pages)
        self.announce_days = announce_days
        self.score_seconds = score_seconds
        self.auto_follow_top = auto_follow_top
        self.min_scored_buys = min_scored_buys
        ensure_schema(self.conn)

    # ------------------------------------------------------------ follow list
    def follow_entries(self) -> List[str]:
        """Names or ids the user asked to follow (case-insensitive)."""
        saved = self.broker.get_state(self.FOLLOW_KEY)
        if saved is None:
            saved = follow_from_env()
            self.broker.set_state(self.FOLLOW_KEY, saved)
        return list(saved)

    def resolve(self, entry: str, members: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        """Members an id or name refers to: exact id, then exact name, then a partial name.

        More than one result means the text is ambiguous (``Scott``, ``Lee``);
        callers must not act on an ambiguous match.
        """
        low = entry.strip().lower()
        if not low:
            return []
        members = self.members() if members is None else members
        by_id = [m for m in members if m["politician_id"].lower() == low]
        if by_id:
            return by_id
        exact = [m for m in members if (m["politician"] or "").lower() == low]
        if exact:
            return exact
        return [m for m in members if low in (m["politician"] or "").lower()]

    def unfollowed_ids(self) -> List[str]:
        """Members the user removed; the automatic ranking must not bring them back."""
        return list(self.broker.get_state(self.UNFOLLOW_KEY, []) or [])

    def follow(self, name: str) -> List[str]:
        """Follow one member. Raises ValueError when the name matches several people."""
        text = name.strip()
        entries = self.follow_entries()
        if not text:
            return entries
        hits = self.resolve(text)
        if len(hits) > 1:
            names = ", ".join(f"{m['politician']} ({m['politician_id']})" for m in hits[:8])
            raise ValueError(f"'{text}' matches {len(hits)} members: {names}. Use the full name or the id in brackets.")
        key = hits[0]["politician_id"] if hits else (text.upper() if is_bioguide_id(text) else text)
        if key.lower() not in {e.lower() for e in entries}:
            entries.append(key)
            self.broker.set_state(self.FOLLOW_KEY, entries)
        blocked = [pid for pid in self.unfollowed_ids() if pid.lower() != key.lower()]
        self.broker.set_state(self.UNFOLLOW_KEY, blocked)
        self.broker.commit()
        return entries

    def unfollow(self, name: str) -> List[str]:
        """Stop following one member, including one the ranking picked automatically."""
        text = name.strip()
        entries = self.follow_entries()
        if not text:
            return entries
        members = self.members()
        followed = self.followed_ids()
        # Prefer someone who is actually followed, so "Pelosi" is unambiguous even if two Pelosis have filed.
        hits = self.resolve(text, [m for m in members if m["politician_id"] in followed]) or self.resolve(text, members)
        if len(hits) > 1:
            names = ", ".join(f"{m['politician']} ({m['politician_id']})" for m in hits[:8])
            raise ValueError(f"'{text}' matches {len(hits)} members: {names}. Use the full name or the id in brackets.")
        drop = {text.lower()}
        if hits:
            drop.update({hits[0]["politician_id"].lower(), (hits[0]["politician"] or "").lower()})
        kept = []
        for entry in entries:
            resolved = self.resolve(entry, members)
            same_member = bool(hits) and len(resolved) == 1 and resolved[0]["politician_id"] == hits[0]["politician_id"]
            if entry.lower() in drop or same_member:
                continue
            kept.append(entry)
        self.broker.set_state(self.FOLLOW_KEY, kept)
        pid = hits[0]["politician_id"] if hits else (text.upper() if is_bioguide_id(text) else None)
        if pid:
            self.broker.set_state(self.UNFOLLOW_KEY, sorted(set(self.unfollowed_ids()) | {pid}))
        self.broker.commit()
        return kept

    def followed_ids(self) -> Dict[str, str]:
        """{politician_id: why} - explicit follows plus the best-scoring members."""
        out: Dict[str, str] = {}
        members = self.members()
        for entry in self.follow_entries():
            hits = self.resolve(entry, members)
            if len(hits) == 1:
                out[hits[0]["politician_id"]] = "you follow them"
            elif not hits and is_bioguide_id(entry):  # a bioguide id with no trades stored yet
                out[entry.upper()] = "you follow them"
            # Several matches: an ambiguous legacy entry is ignored rather than copying strangers.
        blocked = {pid.upper() for pid in self.unfollowed_ids()}
        ranked = sorted(
            (
                m for m in members
                if m["politician_id"].upper() not in blocked
                and (m["scored_buys"] or 0) >= self.min_scored_buys and (m["avg_excess_return"] or 0) > 0 and (m["t_stat"] or 0) >= 1.0
            ),
            key=lambda m: m["t_stat"], reverse=True,
        )
        for m in ranked[: self.auto_follow_top]:
            out.setdefault(m["politician_id"], f"their disclosed buys beat the market by {m['avg_excess_return']:+.1%} on average ({m['scored_buys']} buys)")
        return out

    # ------------------------------------------------------------------ store
    def store(self, trades: Iterable[CongressTrade], now: float) -> List[CongressTrade]:
        """Insert unseen trades. Returns the ones that were new."""
        added: List[CongressTrade] = []
        for t in trades:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO congress_trades(tx_id, politician_id, politician, party, chamber, state, symbol, issuer, "
                "asset_type, side, tx_date, filed_date, published_ts, value, price, owner, filing_url, reporting_gap, first_seen_ts) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t.tx_id, t.politician_id, t.politician, t.party, t.chamber, t.state, t.symbol, t.issuer, t.asset_type, t.side,
                 t.tx_date, t.filed_date, t.published_ts, t.value, t.price, t.owner, t.filing_url, t.reporting_gap, now),
            )
            if cur.rowcount:
                added.append(t)
        return added

    def members(self) -> List[Dict[str, Any]]:
        """Per-member totals and the record of their scored buys."""
        try:
            rows = self.conn.execute(
                "SELECT politician_id, MAX(politician) AS politician, MAX(party) AS party, MAX(chamber) AS chamber, MAX(state) AS state, "
                "COUNT(*) AS trades, SUM(side='buy') AS buys, SUM(side='sell') AS sells, COALESCE(SUM(value), 0) AS volume, "
                "MAX(tx_date) AS last_trade_date, MAX(published_ts) AS last_published_ts "
                "FROM congress_trades GROUP BY politician_id"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        # Several lots of one ticker in one filing are a single decision, not independent evidence.
        scored: Dict[str, List[float]] = {}
        for row in self.conn.execute(
            "SELECT politician_id, AVG(excess_return) AS excess_return FROM congress_trades WHERE excess_return IS NOT NULL "
            "GROUP BY politician_id, symbol, CAST(published_ts / 86400 AS INTEGER)"
        ):
            scored.setdefault(row["politician_id"], []).append(float(row["excess_return"]))
        out = []
        for row in rows:
            rets = scored.get(row["politician_id"], [])
            out.append({
                **dict(row),
                "scored_buys": len(rets),
                "avg_excess_return": sum(rets) / len(rets) if rets else None,
                "beat_market_rate": sum(1 for r in rets if r > 0) / len(rets) if rets else None,
                "t_stat": ind.t_stat(rets) if len(rets) >= 3 else None,
            })
        return out

    # ------------------------------------------------------------------- sync
    async def sync(self, now: Optional[float] = None, *, pages: Optional[int] = None) -> Dict[str, Any]:
        """Pull the newest disclosures (and each followed member's history)."""
        now = time.time() if now is None else now
        first_run = not has_data(self.conn)
        # "Complete" means the stored feed has no gap below its newest trade. A fetch that
        # failed or hit its page cap before reaching known trades leaves a gap, so the
        # next sync re-reads a full backfill instead of stopping at the first known trade.
        complete = bool(self.broker.get_state(self.COMPLETE_KEY, not first_run))
        backfill = first_run or not complete
        max_pages = pages or (self.backfill_pages if backfill else self.catchup_pages)
        new: List[CongressTrade] = []
        error: Optional[str] = None
        reached_known = False
        try:
            for page in range(1, max_pages + 1):
                trades, total_pages = await self.client.fetch_trades(page=page)
                added = self.store(trades, now)
                new.extend(added)
                if page >= total_pages:
                    reached_known = True
                    break
                if not backfill and len(added) < len(trades):
                    reached_known = True  # reached trades we already had
                    if pages is None:
                        break  # an explicit --pages keeps reading to deepen the history
            self.broker.set_state(self.COMPLETE_KEY, bool(backfill or reached_known), now)
            done = set(self.broker.get_state("congress_backfilled", []) or [])
            for pid in self.followed_ids():
                if pid in done:
                    continue
                for page in range(1, 6):
                    trades, total_pages = await self.client.fetch_trades(page=page, politician_id=pid)
                    new.extend(self.store(trades, now))
                    if page >= total_pages:
                        break
                done.add(pid)
            self.broker.set_state("congress_backfilled", sorted(done), now)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if backfill or (new and not reached_known):
                self.broker.set_state(self.COMPLETE_KEY, False, now)

        followed = self.followed_ids()
        if not first_run:
            recent = now - self.announce_days * 86400  # a member's back-history is not news
            for t in sorted(new, key=lambda t: t.published_ts or 0):
                if t.politician_id in followed and (t.published_ts or 0) >= recent:
                    self.broker.log_decision(
                        now, "congress", "disclosure",
                        f"{t.politician} disclosed a {t.side} of {t.symbol or t.issuer or 'an asset'} ({describe_value(t.value)}), traded {t.tx_date}, filed {t.filed_date}",
                        t.symbol, {"tx_id": t.tx_id, "politician_id": t.politician_id, "filing_url": t.filing_url},
                    )
        total = self.conn.execute("SELECT COUNT(*) AS n FROM congress_trades").fetchone()["n"]
        status = {
            "last_sync_ts": now, "new_trades": len(new), "total_trades": int(total), "error": error,
            "followed": followed, "source": "Capitol Trades (House Clerk and Senate eFD filings)",
        }
        prev = self.broker.get_state(self.STATUS_KEY) or {}
        status["last_score_ts"] = prev.get("last_score_ts")
        if error and prev.get("last_success_ts"):
            status["last_success_ts"] = prev["last_success_ts"]
        elif not error:
            status["last_success_ts"] = now
        self.broker.set_state(self.STATUS_KEY, status, now)
        self.broker.commit()
        return status

    # ------------------------------------------------------------------ score
    async def score(self, data, now: Optional[float] = None, *, max_symbols: int = 150, lookback_days: int = 300, benchmark: str = "SPY", horizon_bars: int = 60) -> int:
        """Measure each disclosed buy against the market since it became public.

        Entry is the first daily close *after* the disclosure was published,
        so the number is what a follower could actually have earned. Every buy
        is measured over the same ``horizon_bars`` trading days (or as many as
        exist so far), so old and new disclosures are comparable.
        """
        now = time.time() if now is None else now
        rows = self.conn.execute(
            "SELECT tx_id, symbol, published_ts FROM congress_trades WHERE side='buy' AND symbol IS NOT NULL "
            "AND published_ts >= ? ORDER BY COALESCE(value, 0) DESC",
            (now - lookback_days * 86400,),
        ).fetchall()
        symbols: List[str] = []
        for row in rows:
            if row["symbol"] not in symbols:
                symbols.append(row["symbol"])
        symbols = symbols[:max_symbols]
        bench = await data.get_bars(benchmark, "1d", 320)
        if not bench:
            return 0
        bars_by_symbol: Dict[str, Sequence[Any]] = {}
        for sym in symbols:
            try:
                bars_by_symbol[sym] = await data.get_bars(sym, "1d", 320)
            except Exception:
                bars_by_symbol[sym] = []

        def growth(bars: Sequence[Any], after_ts: float) -> Optional[Tuple[float, int, int]]:
            """(return, first bar ts, last bar ts) over at most ``horizon_bars`` bars after ``after_ts``."""
            later = [b for b in bars if b.ts > after_ts][: horizon_bars + 1]
            if len(later) < 6 or later[0].close <= 0:  # under a week of history says nothing
                return None
            return later[-1].close / later[0].close - 1.0, later[0].ts, later[-1].ts

        scored = 0
        for row in rows:
            bars = bars_by_symbol.get(row["symbol"])
            if not bars:
                continue
            own = growth(bars, row["published_ts"])
            if own is None:
                continue
            # Same window for the index: it starts and ends on the stock's own bars, so a
            # delisted or halted stock is not compared with a market that kept running.
            window = [b for b in bench if own[1] <= b.ts <= own[2]]
            if len(window) < 2 or window[0].close <= 0:
                continue
            market = window[-1].close / window[0].close - 1.0
            self.conn.execute("UPDATE congress_trades SET excess_return=?, scored_ts=? WHERE tx_id=?", (own[0] - market, now, row["tx_id"]))
            scored += 1
        status = self.broker.get_state(self.STATUS_KEY) or {}
        status.update({"last_score_ts": now, "scored_buys": scored, "followed": self.followed_ids()})
        self.broker.set_state(self.STATUS_KEY, status, now)
        self.broker.commit()
        return scored

    async def refresh(self, now: float, data=None) -> Optional[Dict[str, Any]]:
        """Called every agent tick; does work only when a poll or re-score is due."""
        status = self.broker.get_state(self.STATUS_KEY) or {}
        result = None
        if now - float(status.get("last_sync_ts") or 0) >= self.poll_seconds:
            result = await self.sync(now)
            status = result
        if data is not None and not status.get("error") and now - float(status.get("last_score_ts") or 0) >= self.score_seconds:
            try:
                await self.score(data, now)
            except Exception as exc:
                self.broker.log_decision(now, "congress", "error", f"could not score disclosed trades: {type(exc).__name__}: {exc}")
                self.broker.commit()
        return result

    async def close(self) -> None:
        await self.client.close()


# -------------------------------------------------------- queries for sleeves
def fresh_followed_buys(conn: sqlite3.Connection, followed: Iterable[str], *, since_ts: float, min_value: float) -> List[sqlite3.Row]:
    """Tradable buys by followed members published since ``since_ts``, biggest first."""
    ids = list(followed)
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    try:
        return conn.execute(
            f"SELECT * FROM congress_trades WHERE side='buy' AND symbol IS NOT NULL AND published_ts >= ? "
            f"AND COALESCE(value, 0) >= ? AND politician_id IN ({marks}) ORDER BY value DESC, published_ts DESC",
            (since_ts, min_value, *ids),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def followed_sale_since(conn: sqlite3.Connection, politician_id: str, symbol: str, since_ts: float) -> Optional[sqlite3.Row]:
    try:
        return conn.execute(
            "SELECT * FROM congress_trades WHERE side='sell' AND politician_id=? AND symbol=? AND published_ts > ? ORDER BY published_ts DESC LIMIT 1",
            (politician_id, symbol, since_ts),
        ).fetchone()
    except sqlite3.OperationalError:
        return None


def followed_from_status(broker) -> Dict[str, str]:
    """The follow list as last published by the tracker (no network, no scoring)."""
    try:
        status = broker.get_state(CongressTracker.STATUS_KEY) or {}
    except sqlite3.OperationalError:
        return {}
    followed = status.get("followed") or {}
    return dict(followed) if isinstance(followed, dict) else {}


def utc_day(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") if ts else "-"
