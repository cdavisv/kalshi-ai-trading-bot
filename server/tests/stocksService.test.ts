import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import type { DatabaseSync as DatabaseSyncType } from "node:sqlite";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { getFollowPayload, getStocksPayload } from "../src/services/stocksService.js";

// Loaded through require so bundlers (vitest/vite) do not try to resolve the
// built-in "node:sqlite" module as a file.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite") as typeof import("node:sqlite");
type DatabaseSync = DatabaseSyncType;

let dir: string;

function stockDb(): DatabaseSync {
  const db = new DatabaseSync(path.join(dir, "stocks.db"));
  db.exec(`
    CREATE TABLE account (book TEXT PRIMARY KEY, cash REAL, starting_cash REAL, created_ts REAL);
    CREATE TABLE positions (id INTEGER PRIMARY KEY, book TEXT, sleeve TEXT, symbol TEXT, qty REAL, avg_price REAL,
      opened_ts REAL, stop_price REAL, high_water REAL, last_price REAL, entry_reason TEXT, meta_json TEXT);
    CREATE TABLE closed_trades (id INTEGER PRIMARY KEY, book TEXT, sleeve TEXT, symbol TEXT, qty REAL, entry_price REAL,
      exit_price REAL, entry_ts REAL, exit_ts REAL, pnl REAL, pnl_pct REAL, fees REAL, entry_reason TEXT, exit_reason TEXT);
    CREATE TABLE equity_curve (ts REAL, book TEXT, equity REAL, cash REAL, positions_value REAL);
    CREATE TABLE decisions (id INTEGER PRIMARY KEY, ts REAL, sleeve TEXT, symbol TEXT, action TEXT, detail TEXT, data_json TEXT);
    CREATE TABLE news (id INTEGER PRIMARY KEY, symbol TEXT, title TEXT, link TEXT, source TEXT, published_ts REAL, fetched_ts REAL, sentiment REAL, scorer TEXT);
    CREATE TABLE quotes (symbol TEXT PRIMARY KEY, price REAL, prev_close REAL, ts REAL, name TEXT, signals_json TEXT);
    CREATE TABLE kv (key TEXT PRIMARY KEY, value_json TEXT, updated_ts REAL);
  `);
  return db;
}

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "stocks-service-"));
  process.env.STOCKS_DB_PATH = path.join(dir, "stocks.db");
  process.env.FOLLOW_DB_PATH = path.join(dir, "follow.db");
});

afterEach(() => {
  delete process.env.STOCKS_DB_PATH;
  delete process.env.FOLLOW_DB_PATH;
  fs.rmSync(dir, { recursive: true, force: true });
});

describe("stocks payload", () => {
  it("reports unavailable when the agent has never run", () => {
    const payload = getStocksPayload();
    expect(payload.available).toBe(false);
    expect(payload.agent.status).toBe("never_started");
    expect(payload.positions).toEqual([]);
  });

  it("values the account from main-book positions only and keeps shadow trades out of equity", () => {
    const db = stockDb();
    const now = Date.now() / 1000;
    db.exec(`
      INSERT INTO account VALUES ('main', 40000, 100000, ${now});
      INSERT INTO positions (book, sleeve, symbol, qty, avg_price, opened_ts, last_price, entry_reason)
        VALUES ('main', 'core', 'SPY', 100, 500, ${now}, 550, 'core'),
               ('shadow', 'scalper', 'TSLA', 10, 300, ${now}, 330, 'trial');
      INSERT INTO closed_trades (book, sleeve, symbol, qty, entry_price, exit_price, entry_ts, exit_ts, pnl, pnl_pct, fees)
        VALUES ('main', 'pullback', 'AAPL', 5, 100, 110, ${now}, ${now}, 50, 0.1, 0),
               ('main', 'pullback', 'MSFT', 5, 100, 90, ${now}, ${now}, -50, -0.1, 0),
               ('shadow', 'scalper', 'AMD', 5, 100, 200, ${now}, ${now}, 500, 1.0, 0);
      INSERT INTO kv VALUES ('heartbeat', '{"ts": ${now}, "status": "trading"}', ${now});
      INSERT INTO kv VALUES ('day', '{"day": "2026-11-17", "start_equity": 94000}', ${now});
      INSERT INTO kv VALUES ('allocator', '{"sleeves": {"pullback": {"book": "main", "weight": 0.2, "note": "base"}, "scalper": {"book": "shadow", "weight": 0, "note": "trial"}}}', ${now});
      INSERT INTO quotes VALUES ('SPY', 550, 500, ${now}, 'SPDR S&P 500', '{"verdict": "Holding (core)", "reviewed_ts": ${now}, "rsi2": 55.5}');
    `);
    db.close();

    const payload = getStocksPayload();
    expect(payload.available).toBe(true);
    expect(payload.agent.status).toBe("trading");
    expect(payload.account?.equity).toBeCloseTo(95000);
    expect(payload.account?.totalReturnPct).toBeCloseTo(-5);
    expect(payload.account?.dayChange).toBeCloseTo(1000);
    expect(payload.account?.closedTrades).toBe(2);
    expect(payload.account?.realizedPnl).toBeCloseTo(0);
    expect(payload.account?.winRate).toBeCloseTo(50);
    expect(payload.positions.map((p) => p.symbol)).toEqual(["SPY"]);
    expect(payload.shadowPositions.map((p) => p.symbol)).toEqual(["TSLA"]);
    expect(payload.watchlist[0]).toMatchObject({ symbol: "SPY", verdict: "Holding (core)", rsi2: 55.5 });
    expect(payload.watchlist[0].changePct).toBeCloseTo(10);
    expect(payload.watchlist[0].reviewedAt).toBeTruthy();
    const scalper = payload.sleeves.find((s) => s.name === "scalper");
    expect(scalper).toMatchObject({ book: "shadow", closedTrades: 1, realizedPnl: 500 });
  });

  it("marks the agent stopped when its heartbeat is stale", () => {
    const db = stockDb();
    const old = Date.now() / 1000 - 3600;
    db.exec(`
      INSERT INTO account VALUES ('main', 100000, 100000, ${old});
      INSERT INTO kv VALUES ('heartbeat', '{"ts": ${old}, "status": "trading"}', ${old});
    `);
    db.close();
    const payload = getStocksPayload();
    expect(payload.agent.status).toBe("stopped");
    expect(payload.agent.reportedStatus).toBe("trading");
  });
});

describe("follow payload", () => {
  it("reports unavailable when the follow agent has never run", () => {
    expect(getFollowPayload().available).toBe(false);
  });

  it("lists followed accounts first with their evidence and review time", () => {
    const db = new DatabaseSync(path.join(dir, "follow.db"));
    const now = Date.now() / 1000;
    db.exec(`
      CREATE TABLE account (id INTEGER PRIMARY KEY, cash REAL, starting_cash REAL, created_ts REAL);
      CREATE TABLE accounts (wallet TEXT PRIMARY KEY, name TEXT, pnl_month REAL, volume_month REAL, pnl_all REAL, rank_month INTEGER,
        bot_score REAL, bot_label TEXT, style TEXT, verdict_json TEXT, followed INTEGER, follow_reason TEXT, reviewed_ts REAL, last_trade_ts REAL, first_seen_ts REAL);
      CREATE TABLE signals (id INTEGER PRIMARY KEY, key TEXT, wallet TEXT, seen_ts REAL, trade_ts REAL, side TEXT, token_id TEXT, title TEXT,
        outcome TEXT, slug TEXT, price REAL, size REAL, usd REAL, decision TEXT, decision_reason TEXT);
      CREATE TABLE positions (token_id TEXT PRIMARY KEY, wallet TEXT, title TEXT, outcome TEXT, slug TEXT, qty REAL, avg_price REAL, their_price REAL,
        opened_ts REAL, last_price REAL, marked_ts REAL, resolution_checked_ts REAL);
      CREATE TABLE closed_trades (id INTEGER PRIMARY KEY, token_id TEXT, wallet TEXT, title TEXT, outcome TEXT, qty REAL, entry_price REAL,
        exit_price REAL, entry_ts REAL, exit_ts REAL, pnl REAL, pnl_pct REAL, exit_reason TEXT);
      CREATE TABLE equity_curve (ts REAL PRIMARY KEY, equity REAL, cash REAL, positions_value REAL);
      CREATE TABLE reviews (id INTEGER PRIMARY KEY, ts REAL, kind TEXT, subject TEXT, detail TEXT);
      CREATE TABLE kv (key TEXT PRIMARY KEY, value_json TEXT, updated_ts REAL);
      INSERT INTO account VALUES (1, 9800, 10000, ${now});
      INSERT INTO accounts VALUES ('0xhuman', 'person', 900000, 1000000, NULL, 1, 0.1, 'human-like', 'directional', '{"reasons": ["goes quiet 8h a day"]}', 0, 'not followed', ${now}, ${now}, ${now});
      INSERT INTO accounts VALUES ('0xbot', 'machine', 500000, 5000000, 2000000, 2, 0.8, 'bot', 'directional', '{"reasons": ["400 trades a day"], "trades_per_day": 400}', 1, 'FOLLOWING: #1', ${now}, ${now}, ${now});
      INSERT INTO positions VALUES ('tok', '0xbot', 'Game', 'Home', 'game', 250, 0.8, 0.79, ${now}, 0.9, ${now}, ${now});
      INSERT INTO signals (key, wallet, seen_ts, trade_ts, side, token_id, title, outcome, price, size, usd, decision, decision_reason)
        VALUES ('k1', '0xbot', ${now}, ${now}, 'BUY', 'tok', 'Game', 'Home', 0.79, 1000, 790, 'copied', 'bought'),
               ('k2', '0xbot', ${now}, ${now}, 'SELL', 'other', 'Other', 'Away', 0.5, 10, 5, 'ignored', 'not held');
      INSERT INTO kv VALUES ('heartbeat', '{"ts": ${now}, "status": "running"}', ${now});
      INSERT INTO kv VALUES ('last_review', '{"ts": ${now}, "reviewed": 2, "bots": 1, "following": 1}', ${now});
    `);
    db.close();

    const payload = getFollowPayload();
    expect(payload.available).toBe(true);
    expect(payload.agent.status).toBe("running");
    expect(payload.accounts.map((a) => a.name)).toEqual(["machine", "person"]);
    expect(payload.accounts[0]).toMatchObject({ followed: true, botLabel: "bot", evidence: ["400 trades a day"], edgePct: 10 });
    expect(payload.account?.equity).toBeCloseTo(9800 + 250 * 0.9);
    expect(payload.positions[0]).toMatchObject({ followedAccount: "machine", outcome: "Home" });
    expect(payload.signals).toHaveLength(1);
    expect(payload.reviewSummary).toEqual({ reviewed: 2, bots: 1, following: 1 });
    expect(payload.lastAccountReviewAt).toBeTruthy();
  });
});
