"""Paper brokerage for the stock agent, persisted in its own SQLite file.

Books
-----
``main``    the real paper account: cash-constrained, long-only, no margin.
``shadow``  zero-capital trial book. Sleeves that have not yet proven an edge
            trade here at a fixed notional so their track record can be
            measured without risking the account.

Fills are simulated at the latest quote plus slippage against the trader, with
the FINRA trading-activity fee charged on sells. A stale or missing quote
rejects the order instead of inventing a price.

``Broker`` is the seam for a real brokerage adapter: anything that implements
``buy`` / ``sell`` / ``positions`` / ``equity`` can replace ``PaperBroker``.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

MAIN = "main"
SHADOW = "shadow"

TAF_PER_SHARE = 0.000166  # FINRA trading activity fee (sells), capped per trade
TAF_CAP = 8.30

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    book TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    starting_cash REAL NOT NULL,
    created_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book TEXT NOT NULL,
    sleeve TEXT NOT NULL,
    symbol TEXT NOT NULL,
    qty REAL NOT NULL,
    avg_price REAL NOT NULL,
    opened_ts REAL NOT NULL,
    stop_price REAL,
    high_water REAL,
    last_price REAL,
    entry_reason TEXT,
    meta_json TEXT,
    UNIQUE(book, symbol)
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    book TEXT NOT NULL,
    sleeve TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    fees REAL NOT NULL,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS closed_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book TEXT NOT NULL,
    sleeve TEXT NOT NULL,
    symbol TEXT NOT NULL,
    qty REAL NOT NULL,
    entry_price REAL NOT NULL,
    exit_price REAL NOT NULL,
    entry_ts REAL NOT NULL,
    exit_ts REAL NOT NULL,
    pnl REAL NOT NULL,
    pnl_pct REAL NOT NULL,
    fees REAL NOT NULL,
    entry_reason TEXT,
    exit_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_closed_trades_exit ON closed_trades(book, exit_ts);
CREATE TABLE IF NOT EXISTS equity_curve (
    ts REAL NOT NULL,
    book TEXT NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    positions_value REAL NOT NULL,
    PRIMARY KEY (book, ts)
);
CREATE TABLE IF NOT EXISTS benchmark_curve (
    ts REAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    sleeve TEXT NOT NULL,
    symbol TEXT,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    data_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(ts);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT,
    source TEXT,
    published_ts REAL,
    fetched_ts REAL NOT NULL,
    sentiment REAL,
    scorer TEXT,
    UNIQUE(symbol, title)
);
CREATE TABLE IF NOT EXISTS quotes (
    symbol TEXT PRIMARY KEY,
    price REAL NOT NULL,
    prev_close REAL,
    ts REAL NOT NULL,
    name TEXT,
    signals_json TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_ts REAL NOT NULL
);
"""


class OrderRejected(Exception):
    """Raised when the paper broker refuses an order (no cash, stale quote...)."""


@dataclass
class Position:
    id: int
    book: str
    sleeve: str
    symbol: str
    qty: float
    avg_price: float
    opened_ts: float
    stop_price: Optional[float]
    high_water: Optional[float]
    last_price: Optional[float]
    entry_reason: Optional[str]
    meta: Dict[str, Any]

    @property
    def cost(self) -> float:
        return self.qty * self.avg_price

    def value(self, price: Optional[float] = None) -> float:
        return self.qty * (price if price is not None else (self.last_price or self.avg_price))


class Broker:
    """Minimal brokerage interface the agent relies on."""

    def buy(self, *args, **kwargs):  # pragma: no cover - interface
        raise NotImplementedError

    def sell(self, *args, **kwargs):  # pragma: no cover - interface
        raise NotImplementedError


def default_db_path() -> str:
    return os.environ.get("STOCKS_DB_PATH", "stock_trading.db")


class PaperBroker(Broker):
    def __init__(
        self,
        db_path: Optional[str] = None,
        *,
        starting_cash: float = 100_000.0,
        slippage_bps: float = 2.0,
        commission_per_trade: float = 0.0,
        shadow_notional: float = 5_000.0,
    ):
        self.db_path = db_path or default_db_path()
        self.slippage = slippage_bps / 10_000.0
        self.commission = commission_per_trade
        self.shadow_notional = shadow_notional
        self.conn = sqlite3.connect(self.db_path, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self._ensure_account(starting_cash)

    # ------------------------------------------------------------------ setup
    def _ensure_account(self, starting_cash: float) -> None:
        import time

        if self.conn.execute("SELECT 1 FROM account WHERE book=?", (MAIN,)).fetchone() is None:
            self.conn.execute(
                "INSERT INTO account(book, cash, starting_cash, created_ts) VALUES (?,?,?,?)",
                (MAIN, starting_cash, starting_cash, time.time()),
            )
            self.conn.commit()

    def reset(self, starting_cash: float) -> None:
        """Wipe all paper state and start a fresh account."""
        for table in ("account", "positions", "fills", "closed_trades", "equity_curve", "benchmark_curve", "decisions", "news", "quotes", "kv"):
            self.conn.execute(f"DELETE FROM {table}")
        self.conn.commit()
        self._ensure_account(starting_cash)

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- queries
    @property
    def cash(self) -> float:
        return float(self.conn.execute("SELECT cash FROM account WHERE book=?", (MAIN,)).fetchone()["cash"])

    @property
    def starting_cash(self) -> float:
        return float(self.conn.execute("SELECT starting_cash FROM account WHERE book=?", (MAIN,)).fetchone()["starting_cash"])

    def _row_to_position(self, row: sqlite3.Row) -> Position:
        return Position(
            id=row["id"], book=row["book"], sleeve=row["sleeve"], symbol=row["symbol"], qty=row["qty"],
            avg_price=row["avg_price"], opened_ts=row["opened_ts"], stop_price=row["stop_price"],
            high_water=row["high_water"], last_price=row["last_price"], entry_reason=row["entry_reason"],
            meta=json.loads(row["meta_json"] or "{}"),
        )

    def positions(self, book: str = MAIN, sleeve: Optional[str] = None) -> List[Position]:
        sql, args = "SELECT * FROM positions WHERE book=?", [book]
        if sleeve:
            sql += " AND sleeve=?"
            args.append(sleeve)
        return [self._row_to_position(r) for r in self.conn.execute(sql + " ORDER BY opened_ts", args)]

    def position(self, symbol: str, book: str = MAIN) -> Optional[Position]:
        row = self.conn.execute("SELECT * FROM positions WHERE book=? AND symbol=?", (book, symbol)).fetchone()
        return self._row_to_position(row) if row else None

    def positions_value(self, book: str = MAIN) -> float:
        return sum(p.value() for p in self.positions(book))

    def equity(self) -> float:
        return self.cash + self.positions_value(MAIN)

    def sleeve_value(self, sleeve: str, book: str = MAIN) -> float:
        return sum(p.value() for p in self.positions(book, sleeve))

    # ----------------------------------------------------------------- orders
    def buy(
        self,
        symbol: str,
        notional: float,
        price: float,
        ts: float,
        *,
        sleeve: str,
        book: str = MAIN,
        reason: str = "",
        stop_price: Optional[float] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Position:
        """Market-buy ``notional`` dollars of ``symbol`` at ``price`` + slippage."""
        if price is None or price <= 0:
            raise OrderRejected(f"{symbol}: no valid price")
        if notional <= 0:
            raise OrderRejected(f"{symbol}: non-positive order size")
        fill = price * (1.0 + self.slippage)
        qty = round(notional / fill, 4)
        if qty <= 0:
            raise OrderRejected(f"{symbol}: order too small")
        cost = qty * fill + self.commission
        if book == MAIN and cost > self.cash + 1e-6:
            raise OrderRejected(f"{symbol}: needs ${cost:,.2f}, cash ${self.cash:,.2f}")

        existing = self.position(symbol, book)
        if existing and existing.sleeve != sleeve:
            raise OrderRejected(f"{symbol}: already held by sleeve {existing.sleeve}")
        with self.conn:
            if book == MAIN:
                self.conn.execute("UPDATE account SET cash = cash - ? WHERE book=?", (cost, MAIN))
            if existing:
                new_qty = existing.qty + qty
                new_avg = (existing.cost + qty * fill) / new_qty
                merged_meta = {**existing.meta, **(meta or {})}
                merged_meta["fees"] = existing.meta.get("fees", 0.0) + self.commission
                self.conn.execute(
                    "UPDATE positions SET qty=?, avg_price=?, last_price=?, stop_price=COALESCE(?, stop_price), "
                    "high_water=MAX(COALESCE(high_water, 0), ?), meta_json=? WHERE id=?",
                    (new_qty, new_avg, price, stop_price, price, json.dumps(merged_meta), existing.id),
                )
            else:
                full_meta = {**(meta or {}), "fees": self.commission}
                self.conn.execute(
                    "INSERT INTO positions(book, sleeve, symbol, qty, avg_price, opened_ts, stop_price, high_water, "
                    "last_price, entry_reason, meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (book, sleeve, symbol, qty, fill, ts, stop_price, price, price, reason, json.dumps(full_meta)),
                )
            self.conn.execute(
                "INSERT INTO fills(ts, book, sleeve, symbol, side, qty, price, fees, reason) VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, book, sleeve, symbol, "buy", qty, fill, self.commission, reason),
            )
        return self.position(symbol, book)  # type: ignore[return-value]

    def sell(
        self,
        symbol: str,
        price: float,
        ts: float,
        *,
        book: str = MAIN,
        qty: Optional[float] = None,
        reason: str = "",
    ) -> float:
        """Market-sell ``qty`` shares (default: whole position). Returns realized P&L."""
        pos = self.position(symbol, book)
        if pos is None:
            raise OrderRejected(f"{symbol}: no position to sell")
        if price is None or price <= 0:
            raise OrderRejected(f"{symbol}: no valid price")
        sell_qty = pos.qty if qty is None else min(float(qty), pos.qty)
        if sell_qty <= 0:
            raise OrderRejected(f"{symbol}: non-positive sell size")
        fill = price * (1.0 - self.slippage)
        fees = min(TAF_CAP, TAF_PER_SHARE * sell_qty) + self.commission
        proceeds = sell_qty * fill - fees
        share = sell_qty / pos.qty
        entry_fees = float(pos.meta.get("fees", 0.0)) * share
        pnl = proceeds - sell_qty * pos.avg_price - entry_fees
        pnl_pct = pnl / (sell_qty * pos.avg_price) if pos.avg_price > 0 else 0.0
        remaining = round(pos.qty - sell_qty, 4)
        with self.conn:
            if book == MAIN:
                self.conn.execute("UPDATE account SET cash = cash + ? WHERE book=?", (proceeds, MAIN))
            if remaining <= 1e-6:
                self.conn.execute("DELETE FROM positions WHERE id=?", (pos.id,))
            else:
                meta = dict(pos.meta)
                meta["fees"] = float(pos.meta.get("fees", 0.0)) - entry_fees
                self.conn.execute(
                    "UPDATE positions SET qty=?, last_price=?, meta_json=? WHERE id=?",
                    (remaining, price, json.dumps(meta), pos.id),
                )
            self.conn.execute(
                "INSERT INTO fills(ts, book, sleeve, symbol, side, qty, price, fees, reason) VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, book, pos.sleeve, symbol, "sell", sell_qty, fill, fees, reason),
            )
            self.conn.execute(
                "INSERT INTO closed_trades(book, sleeve, symbol, qty, entry_price, exit_price, entry_ts, exit_ts, pnl, "
                "pnl_pct, fees, entry_reason, exit_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (book, pos.sleeve, symbol, sell_qty, pos.avg_price, fill, pos.opened_ts, ts, pnl, pnl_pct,
                 fees + entry_fees, pos.entry_reason, reason),
            )
        return pnl

    # ------------------------------------------------------------- bookkeeping
    def mark(self, symbol: str, price: float) -> None:
        """Mark open positions in ``symbol`` to ``price`` and ratchet the high-water mark."""
        self.conn.execute(
            "UPDATE positions SET last_price=?, high_water=MAX(COALESCE(high_water, 0), ?) WHERE symbol=?",
            (price, price, symbol),
        )

    def set_stop(self, position_id: int, stop_price: Optional[float]) -> None:
        self.conn.execute("UPDATE positions SET stop_price=? WHERE id=?", (stop_price, position_id))

    def update_meta(self, position_id: int, meta: Dict[str, Any]) -> None:
        self.conn.execute("UPDATE positions SET meta_json=? WHERE id=?", (json.dumps(meta), position_id))

    def record_equity(self, ts: float, *, benchmark: Optional[str] = None, benchmark_price: Optional[float] = None) -> float:
        """Snapshot the account (and the benchmark's price, for an honest comparison)."""
        if benchmark and benchmark_price and benchmark_price > 0:
            self.conn.execute(
                "INSERT OR REPLACE INTO benchmark_curve(ts, symbol, price) VALUES (?,?,?)", (ts, benchmark, benchmark_price)
            )
        cash, value = self.cash, self.positions_value(MAIN)
        self.conn.execute(
            "INSERT OR REPLACE INTO equity_curve(ts, book, equity, cash, positions_value) VALUES (?,?,?,?,?)",
            (ts, MAIN, cash + value, cash, value),
        )
        return cash + value

    def log_decision(self, ts: float, sleeve: str, action: str, detail: str, symbol: Optional[str] = None, data: Optional[dict] = None) -> None:
        self.conn.execute(
            "INSERT INTO decisions(ts, sleeve, symbol, action, detail, data_json) VALUES (?,?,?,?,?,?)",
            (ts, sleeve, symbol, action, detail, json.dumps(data) if data else None),
        )

    def upsert_quote(self, symbol: str, price: float, ts: float, prev_close: Optional[float], name: Optional[str], signals: Optional[dict] = None) -> None:
        self.conn.execute(
            "INSERT INTO quotes(symbol, price, prev_close, ts, name, signals_json) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET price=excluded.price, ts=excluded.ts, "
            "prev_close=COALESCE(excluded.prev_close, quotes.prev_close), name=COALESCE(excluded.name, quotes.name), "
            "signals_json=COALESCE(excluded.signals_json, quotes.signals_json)",
            (symbol, price, prev_close, ts, name, json.dumps(signals) if signals else None),
        )

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value_json FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_state(self, key: str, value: Any, ts: Optional[float] = None) -> None:
        import time

        self.conn.execute(
            "INSERT INTO kv(key, value_json, updated_ts) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (key, json.dumps(value), ts if ts is not None else time.time()),
        )

    def commit(self) -> None:
        self.conn.commit()

    def closed_trades(self, book: Optional[str] = None, sleeve: Optional[str] = None, limit: int = 500) -> List[sqlite3.Row]:
        sql, args, where = "SELECT * FROM closed_trades", [], []
        if book:
            where.append("book=?")
            args.append(book)
        if sleeve:
            where.append("sleeve=?")
            args.append(sleeve)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY exit_ts DESC LIMIT ?"
        args.append(limit)
        return list(self.conn.execute(sql, args))
