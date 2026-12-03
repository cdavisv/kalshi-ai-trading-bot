"""The follow agent: review accounts, pick the best bots, paper-copy them.

Every cycle writes down *what was reviewed and when*: each account review,
each trade the followed accounts made, and the copy / skip decision with its
reason all carry a timestamp, so the dashboard can show exactly what the agent
looked at.

Paper only. Positions are simulated in their own SQLite file; nothing here can
place an order on any venue.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from src.follow.detect import BotVerdict, analyze
from src.follow.polymarket import Book, LeaderboardEntry, PolymarketClient, Trade

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY CHECK (id = 1), cash REAL NOT NULL, starting_cash REAL NOT NULL, created_ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
    wallet TEXT PRIMARY KEY,
    name TEXT,
    pnl_month REAL,
    volume_month REAL,
    pnl_all REAL,
    rank_month INTEGER,
    bot_score REAL,
    bot_label TEXT,
    style TEXT,
    verdict_json TEXT,
    followed INTEGER NOT NULL DEFAULT 0,
    follow_reason TEXT,
    reviewed_ts REAL,
    last_trade_ts REAL,
    first_seen_ts REAL
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    wallet TEXT NOT NULL,
    seen_ts REAL NOT NULL,
    trade_ts REAL NOT NULL,
    side TEXT NOT NULL,
    token_id TEXT NOT NULL,
    title TEXT,
    outcome TEXT,
    slug TEXT,
    price REAL NOT NULL,
    size REAL NOT NULL,
    usd REAL NOT NULL,
    decision TEXT,
    decision_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_signals_seen ON signals(seen_ts);
CREATE TABLE IF NOT EXISTS positions (
    token_id TEXT PRIMARY KEY,
    wallet TEXT NOT NULL,
    title TEXT,
    outcome TEXT,
    slug TEXT,
    qty REAL NOT NULL,
    avg_price REAL NOT NULL,
    their_price REAL,
    opened_ts REAL NOT NULL,
    last_price REAL,
    marked_ts REAL,
    resolution_checked_ts REAL
);
CREATE TABLE IF NOT EXISTS closed_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id TEXT NOT NULL,
    wallet TEXT NOT NULL,
    title TEXT,
    outcome TEXT,
    qty REAL NOT NULL,
    entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    entry_ts REAL NOT NULL,
    exit_ts REAL NOT NULL,
    pnl REAL NOT NULL,
    pnl_pct REAL NOT NULL,
    exit_reason TEXT
);
CREATE TABLE IF NOT EXISTS equity_curve (ts REAL PRIMARY KEY, equity REAL NOT NULL, cash REAL NOT NULL, positions_value REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_ts ON reviews(ts);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_ts REAL NOT NULL);
"""


def default_db_path() -> str:
    return os.environ.get("FOLLOW_DB_PATH", "follow_trading.db")


@dataclass
class FollowConfig:
    starting_cash: float = 10_000.0
    tick_seconds: float = 60.0
    review_interval_seconds: float = 1800.0
    leaderboard_size: int = 40
    max_followed: int = 8
    min_bot_score: float = 0.4
    # A market maker's fills are spread capture, not opinions; only follow one
    # if its profit per dollar traded shows it is really taking positions.
    min_edge_for_market_maker: float = 0.02
    copy_notional: float = 200.0
    max_positions: int = 25
    min_signal_usd: float = 250.0
    min_price: float = 0.05
    max_price: float = 0.95
    max_chase: float = 0.03  # do not pay more than this above the bot's fill
    max_signal_age_seconds: float = 900.0
    resolution_check_seconds: float = 600.0


class FollowStore:
    def __init__(self, db_path: Optional[str] = None, starting_cash: float = 10_000.0):
        self.db_path = db_path or default_db_path()
        self.conn = sqlite3.connect(self.db_path, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        if self.conn.execute("SELECT 1 FROM account").fetchone() is None:
            self.conn.execute("INSERT INTO account(id, cash, starting_cash, created_ts) VALUES (1,?,?,?)", (starting_cash, starting_cash, time.time()))
            self.conn.commit()

    def reset(self, starting_cash: float) -> None:
        for table in ("account", "accounts", "signals", "positions", "closed_trades", "equity_curve", "reviews", "kv"):
            self.conn.execute(f"DELETE FROM {table}")
        self.conn.execute("INSERT INTO account(id, cash, starting_cash, created_ts) VALUES (1,?,?,?)", (starting_cash, starting_cash, time.time()))
        self.conn.commit()

    @property
    def cash(self) -> float:
        return float(self.conn.execute("SELECT cash FROM account").fetchone()["cash"])

    @property
    def starting_cash(self) -> float:
        return float(self.conn.execute("SELECT starting_cash FROM account").fetchone()["starting_cash"])

    def positions(self) -> List[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM positions ORDER BY opened_ts"))

    def positions_value(self) -> float:
        return sum(r["qty"] * (r["last_price"] if r["last_price"] is not None else r["avg_price"]) for r in self.positions())

    def equity(self) -> float:
        return self.cash + self.positions_value()

    def review(self, ts: float, kind: str, detail: str, subject: Optional[str] = None) -> None:
        self.conn.execute("INSERT INTO reviews(ts, kind, subject, detail) VALUES (?,?,?,?)", (ts, kind, subject, detail))

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value_json FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_state(self, key: str, value: Any, ts: float) -> None:
        self.conn.execute(
            "INSERT INTO kv(key, value_json, updated_ts) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (key, json.dumps(value), ts),
        )

    def open_position(self, trade: Trade, qty: float, price: float, ts: float) -> None:
        with self.conn:
            self.conn.execute("UPDATE account SET cash = cash - ?", (qty * price,))
            self.conn.execute(
                "INSERT INTO positions(token_id, wallet, title, outcome, slug, qty, avg_price, their_price, opened_ts, last_price, marked_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (trade.token_id, trade.wallet, trade.title, trade.outcome, trade.slug, qty, price, trade.price, ts, price, ts),
            )

    def close_position(self, token_id: str, price: float, ts: float, reason: str) -> Optional[float]:
        row = self.conn.execute("SELECT * FROM positions WHERE token_id=?", (token_id,)).fetchone()
        if row is None:
            return None
        pnl = row["qty"] * (price - row["avg_price"])
        pct = price / row["avg_price"] - 1.0 if row["avg_price"] > 0 else 0.0
        with self.conn:
            self.conn.execute("UPDATE account SET cash = cash + ?", (row["qty"] * price,))
            self.conn.execute("DELETE FROM positions WHERE token_id=?", (token_id,))
            self.conn.execute(
                "INSERT INTO closed_trades(token_id, wallet, title, outcome, qty, entry_price, exit_price, entry_ts, exit_ts, pnl, pnl_pct, exit_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (token_id, row["wallet"], row["title"], row["outcome"], row["qty"], row["avg_price"], price, row["opened_ts"], ts, pnl, pct, reason),
            )
        return pnl

    def close(self) -> None:
        self.conn.close()


def choose_followed(rows: Sequence[Dict[str, Any]], cfg: FollowConfig) -> Dict[str, str]:
    """Pick who to follow. Returns {wallet: reason} for every reviewed account."""
    reasons: Dict[str, str] = {}
    eligible = []
    for row in rows:
        wallet, pnl, volume = row["wallet"], row["pnl_month"] or 0.0, row["volume_month"] or 0.0
        edge = pnl / volume if volume > 0 else 0.0
        if row["bot_label"] == "not enough data":
            reasons[wallet] = "not followed: too few recent trades to judge"
        elif (row["bot_score"] or 0.0) < cfg.min_bot_score:
            reasons[wallet] = f"not followed: trades like a person (bot score {row['bot_score']:.2f})"
        elif pnl <= 0:
            reasons[wallet] = "not followed: not profitable this month"
        elif row["style"] == "market maker" and edge < cfg.min_edge_for_market_maker:
            reasons[wallet] = f"not followed: market maker earning {edge:.2%} per dollar traded - its fills are spread capture and cannot be copied"
        else:
            eligible.append((pnl, wallet, edge))
    eligible.sort(reverse=True)
    for i, (pnl, wallet, edge) in enumerate(eligible):
        if i < cfg.max_followed:
            reasons[wallet] = f"FOLLOWING: #{i + 1} most profitable bot this month (${pnl:,.0f}, {edge:.1%} per dollar traded)"
        else:
            reasons[wallet] = f"not followed: profitable bot, but outside the top {cfg.max_followed} by profit"
    return reasons


class FollowAgent:
    def __init__(self, cfg: FollowConfig, client: PolymarketClient, store: FollowStore, *, clock=time.time):
        self.cfg, self.client, self.store, self.clock = cfg, client, store, clock
        self.tick_count = 0

    # ------------------------------------------------------ account review
    async def review_accounts(self, now: float) -> int:
        month, all_time = await asyncio.gather(
            self.client.leaderboard("MONTH", self.cfg.leaderboard_size), self.client.leaderboard("ALL", self.cfg.leaderboard_size)
        )
        if not month:
            self.store.review(now, "error", "Could not load the profit leaderboard; keeping the current follow list")
            return 0
        all_pnl = {e.wallet: e.pnl for e in all_time}
        histories = await asyncio.gather(*(self.client.trades(e.wallet, 500) for e in month))
        rows = []
        for entry, trades in zip(month, histories):
            verdict = analyze(trades)
            rows.append({
                "wallet": entry.wallet, "name": entry.name, "pnl_month": entry.pnl, "volume_month": entry.volume,
                "pnl_all": all_pnl.get(entry.wallet), "rank_month": entry.rank, "bot_score": verdict.score,
                "bot_label": verdict.label, "style": verdict.style, "verdict": verdict,
                "last_trade_ts": max((t.ts for t in trades), default=None),
            })
        reasons = choose_followed(rows, self.cfg)
        previously = {r["wallet"] for r in self.store.conn.execute("SELECT wallet FROM accounts WHERE followed=1")}
        self.store.conn.execute("UPDATE accounts SET followed=0")
        for row in rows:
            reason = reasons[row["wallet"]]
            followed = 1 if reason.startswith("FOLLOWING") else 0
            self.store.conn.execute(
                "INSERT INTO accounts(wallet, name, pnl_month, volume_month, pnl_all, rank_month, bot_score, bot_label, style, verdict_json, followed, follow_reason, reviewed_ts, last_trade_ts, first_seen_ts) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(wallet) DO UPDATE SET name=excluded.name, pnl_month=excluded.pnl_month, "
                "volume_month=excluded.volume_month, pnl_all=COALESCE(excluded.pnl_all, accounts.pnl_all), rank_month=excluded.rank_month, bot_score=excluded.bot_score, "
                "bot_label=excluded.bot_label, style=excluded.style, verdict_json=excluded.verdict_json, followed=excluded.followed, "
                "follow_reason=excluded.follow_reason, reviewed_ts=excluded.reviewed_ts, last_trade_ts=excluded.last_trade_ts",
                (row["wallet"], row["name"], row["pnl_month"], row["volume_month"], row["pnl_all"], row["rank_month"], row["bot_score"],
                 row["bot_label"], row["style"], json.dumps(row["verdict"].to_dict()), followed, reason, now, row["last_trade_ts"], now),
            )
            self.store.review(now, "account", f"{row['name']}: made ${row['pnl_month']:,.0f} this month; {row['bot_label']} ({'; '.join(row['verdict'].reasons)}). {reason}", row["wallet"])
            if followed and row["wallet"] not in previously:
                # Start from now: do not copy trades made before we began following.
                self.store.set_state(f"cursor:{row['wallet']}", {"ts": now - self.cfg.max_signal_age_seconds}, now)
        following = sum(1 for r in reasons.values() if r.startswith("FOLLOWING"))
        bots = sum(1 for r in rows if r["bot_label"] in ("bot", "likely bot"))
        self.store.review(now, "summary", f"Reviewed the {len(rows)} most profitable accounts this month: {bots} trade like bots, following {following}")
        self.store.set_state("last_review", {"ts": now, "reviewed": len(rows), "bots": bots, "following": following}, now)
        return len(rows)

    # ------------------------------------------------------- trade copying
    async def _copy_decision(self, trade: Trade, now: float) -> tuple[str, str]:
        cfg = self.cfg
        if trade.side == "SELL":
            held = self.store.conn.execute("SELECT wallet FROM positions WHERE token_id=?", (trade.token_id,)).fetchone()
            if held is None or held["wallet"] != trade.wallet:
                return "ignored", "the bot sold something we do not hold"
            book = await self.client.book(trade.token_id)
            if book.best_bid is None:
                return "skipped", "the bot sold, but there is no bid to sell into right now"
            pnl = self.store.close_position(trade.token_id, book.best_bid, now, "followed bot sold")
            return "sold", f"the bot sold, so we sold at {book.best_bid:.3f} for {pnl:+,.2f}"
        if now - trade.ts > cfg.max_signal_age_seconds:
            return "skipped", f"trade is {(now - trade.ts) / 60:.0f} min old - too late to follow"
        if trade.usd < cfg.min_signal_usd:
            return "skipped", f"only ${trade.usd:,.0f} - below the ${cfg.min_signal_usd:,.0f} conviction threshold"
        if not (cfg.min_price <= trade.price <= cfg.max_price):
            return "skipped", f"price {trade.price:.3f} is outside {cfg.min_price}-{cfg.max_price} (lottery ticket or near-certain)"
        if self.store.conn.execute("SELECT 1 FROM positions WHERE token_id=?", (trade.token_id,)).fetchone():
            return "skipped", "already holding this outcome"
        if len(self.store.positions()) >= cfg.max_positions:
            return "skipped", f"already at the {cfg.max_positions}-position limit"
        if self.store.cash < cfg.copy_notional:
            return "skipped", "not enough paper cash"
        book = await self.client.book(trade.token_id)
        if book.best_ask is None:
            return "skipped", "no offer to buy from right now"
        if book.best_ask - trade.price > cfg.max_chase:
            return "skipped", f"price already moved to {book.best_ask:.3f} from the bot's {trade.price:.3f} - not chasing"
        if book.best_ask > cfg.max_price:
            return "skipped", f"offer {book.best_ask:.3f} is above the {cfg.max_price} cap"
        qty = round(cfg.copy_notional / book.best_ask, 2)
        self.store.open_position(trade, qty, book.best_ask, now)
        return "copied", f"bought {qty:g} @ {book.best_ask:.3f} (the bot paid {trade.price:.3f} for ${trade.usd:,.0f})"

    async def follow_trades(self, now: float) -> int:
        followed = list(self.store.conn.execute("SELECT wallet, name FROM accounts WHERE followed=1"))
        if not followed:
            return 0
        batches = await asyncio.gather(*(self.client.trades(a["wallet"], 100) for a in followed))
        new_count = 0
        for account, trades in zip(followed, batches):
            cursor = (self.store.get_state(f"cursor:{account['wallet']}") or {}).get("ts", now - self.cfg.max_signal_age_seconds)
            fresh = sorted((t for t in trades if t.ts > cursor), key=lambda t: t.ts)
            # One decision per outcome per poll: a bot's order usually fills in many pieces.
            merged: Dict[tuple, Trade] = {}
            for t in fresh:
                k = (t.token_id, t.side)
                if k in merged:
                    m = merged[k]
                    size = m.size + t.size
                    merged[k] = Trade(m.wallet, m.side, m.token_id, m.condition_id, size, (m.usd + t.usd) / size, max(m.ts, t.ts), m.title, m.outcome, m.slug, m.tx)
                else:
                    merged[k] = t
            for t in merged.values():
                if self.store.conn.execute("SELECT 1 FROM signals WHERE key=?", (t.key,)).fetchone():
                    continue
                decision, reason = await self._copy_decision(t, now)
                self.store.conn.execute(
                    "INSERT OR IGNORE INTO signals(key, wallet, seen_ts, trade_ts, side, token_id, title, outcome, slug, price, size, usd, decision, decision_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (t.key, t.wallet, now, t.ts, t.side, t.token_id, t.title, t.outcome, t.slug, t.price, t.size, t.usd, decision, reason),
                )
                if decision != "ignored":
                    self.store.review(now, "trade", f"{account['name']} {t.side.lower()} ${t.usd:,.0f} of \"{t.outcome}\" in {t.title} @ {t.price:.3f} -> {decision}: {reason}", t.wallet)
                new_count += 1
            if fresh:
                self.store.set_state(f"cursor:{account['wallet']}", {"ts": max(t.ts for t in fresh)}, now)
        self.store.set_state("last_trade_check", {"ts": now, "accounts": len(followed), "new_trades": new_count}, now)
        return new_count

    async def mark_positions(self, now: float) -> None:
        for row in self.store.positions():
            book = await self.client.book(row["token_id"])
            check_due = now - (row["resolution_checked_ts"] or 0) >= self.cfg.resolution_check_seconds
            if book.mid is not None:
                # Value at the bid: that is what the position could be sold for.
                mark = book.best_bid if book.best_bid is not None else book.mid
                self.store.conn.execute("UPDATE positions SET last_price=?, marked_ts=? WHERE token_id=?", (mark, now, row["token_id"]))
            if check_due or book.mid is None:
                settled = await self.client.resolution(row["token_id"])
                self.store.conn.execute("UPDATE positions SET resolution_checked_ts=? WHERE token_id=?", (now, row["token_id"]))
                if settled is not None:
                    pnl = self.store.close_position(row["token_id"], settled, now, "market resolved")
                    self.store.review(now, "trade", f"\"{row['outcome']}\" in {row['title']} resolved at {settled:.2f}: {pnl:+,.2f}", row["wallet"])

    async def tick(self) -> Dict[str, Any]:
        now = self.clock()
        self.tick_count += 1
        last = (self.store.get_state("last_review") or {}).get("ts", 0)
        if now - last >= self.cfg.review_interval_seconds:
            await self.review_accounts(now)
        new_trades = await self.follow_trades(now)
        await self.mark_positions(now)
        equity = self.store.equity()
        self.store.conn.execute(
            "INSERT OR REPLACE INTO equity_curve(ts, equity, cash, positions_value) VALUES (?,?,?,?)",
            (now, equity, self.store.cash, equity - self.store.cash),
        )
        heartbeat = {"ts": now, "status": "running", "tick": self.tick_count, "equity": equity, "new_trades": new_trades,
                     "data_errors": self.client.error_count, "last_data_error": self.client.last_error}
        self.store.set_state("heartbeat", heartbeat, now)
        self.store.conn.commit()
        return heartbeat
