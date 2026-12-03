import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import type { DatabaseSync as DatabaseSyncType } from "node:sqlite";
import { serverConfig } from "../config.js";

// Loaded through require so bundlers (vitest/vite) do not try to resolve the
// built-in "node:sqlite" module as a file.
const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite") as typeof import("node:sqlite");
type DatabaseSync = DatabaseSyncType;

/**
 * Read-only views over the stock paper agent's and the follow agent's SQLite
 * files (written by `python -m src.stocks run` / `python -m src.follow run`).
 * Each request opens the file read-only and closes it again, so the dashboard
 * can never block or corrupt the agents' writes.
 */

type Row = Record<string, unknown>;

function resolvePath(envName: string, fallback: string): string {
  const raw = process.env[envName] || fallback;
  return path.isAbsolute(raw) ? raw : path.join(serverConfig.rootDir, raw);
}

export function stocksDatabasePath(): string {
  return resolvePath("STOCKS_DB_PATH", "stock_trading.db");
}

export function followDatabasePath(): string {
  return resolvePath("FOLLOW_DB_PATH", "follow_trading.db");
}

function withDb<T>(file: string, fallback: T, read: (db: DatabaseSync) => T): T {
  if (!fs.existsSync(file)) {
    return fallback;
  }
  const db = new DatabaseSync(file, { readOnly: true, timeout: 3000 });
  try {
    return read(db);
  } finally {
    db.close();
  }
}

function all(db: DatabaseSync, sql: string, ...params: Array<string | number>): Row[] {
  try {
    return db.prepare(sql).all(...params) as Row[];
  } catch {
    return [];
  }
}

function num(value: unknown, fallback = 0): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function numOrNull(value: unknown): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function str(value: unknown): string {
  return typeof value === "string" ? value : value === null || value === undefined ? "" : String(value);
}

function json<T>(value: unknown, fallback: T): T {
  if (typeof value !== "string" || !value) {
    return fallback;
  }
  try {
    return JSON.parse(value) as T;
  } catch {
    return fallback;
  }
}

function iso(seconds: unknown): string | null {
  const value = numOrNull(seconds);
  return value && value > 0 ? new Date(value * 1000).toISOString() : null;
}

function kv(db: DatabaseSync, key: string): Row | null {
  const row = all(db, "SELECT value_json FROM kv WHERE key = ?", key)[0];
  return row ? json<Row | null>(row.value_json, null) : null;
}

/** Thin an ascending series to at most `max` points, always keeping the last. */
function downsample<T>(rows: T[], max: number): T[] {
  if (rows.length <= max) {
    return rows;
  }
  const step = rows.length / max;
  const out: T[] = [];
  for (let i = 0; i < max; i += 1) {
    out.push(rows[Math.floor(i * step)]);
  }
  out[out.length - 1] = rows[rows.length - 1];
  return out;
}

function agentStatus(heartbeat: Row | null, staleAfterSeconds: number) {
  const ts = numOrNull(heartbeat?.ts);
  const ageSeconds = ts ? Math.max(0, Date.now() / 1000 - ts) : null;
  const reported = str(heartbeat?.status) || "never_started";
  const running = ageSeconds !== null && ageSeconds <= staleAfterSeconds;
  return {
    status: !heartbeat ? "never_started" : running ? reported : "stopped",
    reportedStatus: reported,
    lastTickAt: iso(ts),
    ageSeconds,
    error: str(heartbeat?.error) || str(heartbeat?.last_data_error) || null
  };
}

// ---------------------------------------------------------------- stocks

function mapStockPosition(row: Row) {
  const qty = num(row.qty);
  const avg = num(row.avg_price);
  const last = numOrNull(row.last_price) ?? avg;
  return {
    symbol: str(row.symbol),
    sleeve: str(row.sleeve),
    book: str(row.book),
    quantity: qty,
    avgPrice: avg,
    lastPrice: last,
    marketValue: qty * last,
    unrealizedPnl: qty * (last - avg),
    unrealizedPct: avg > 0 ? (last / avg - 1) * 100 : 0,
    stopPrice: numOrNull(row.stop_price),
    openedAt: iso(row.opened_ts),
    reason: str(row.entry_reason)
  };
}

export function getStocksPayload() {
  const file = stocksDatabasePath();
  const empty = {
    available: false as boolean,
    generatedAt: new Date().toISOString(),
    databasePath: file,
    agent: agentStatus(null, 0),
    lastReviewAt: null as string | null,
    symbolsReviewed: 0,
    regime: null as string | null,
    account: null as null | Record<string, number>,
    sleeves: [] as Array<Record<string, unknown>>,
    positions: [] as ReturnType<typeof mapStockPosition>[],
    shadowPositions: [] as ReturnType<typeof mapStockPosition>[],
    equityCurve: [] as Array<{ timestamp: string; value: number }>,
    decisions: [] as Array<Record<string, unknown>>,
    watchlist: [] as Array<Record<string, unknown>>,
    closedTrades: [] as Array<Record<string, unknown>>,
    news: [] as Array<Record<string, unknown>>
  };

  return withDb(file, empty, (db) => {
    const account = all(db, "SELECT cash, starting_cash FROM account WHERE book = 'main'")[0];
    if (!account) {
      return empty;
    }
    const positionRows = all(db, "SELECT * FROM positions ORDER BY book, qty * COALESCE(last_price, avg_price) DESC");
    const positions = positionRows.filter((r) => r.book === "main").map(mapStockPosition);
    const shadowPositions = positionRows.filter((r) => r.book === "shadow").map(mapStockPosition);
    const cash = num(account.cash);
    const startingCash = num(account.starting_cash);
    const positionsValue = positions.reduce((sum, p) => sum + p.marketValue, 0);
    const equity = cash + positionsValue;

    const day = kv(db, "day");
    const dayStart = numOrNull(day?.start_equity);
    const closed = all(db, "SELECT COUNT(*) AS n, COALESCE(SUM(pnl), 0) AS pnl, COALESCE(SUM(pnl > 0), 0) AS wins FROM closed_trades WHERE book = 'main'")[0] ?? {};
    const closedCount = num(closed.n);

    const allocator = kv(db, "allocator");
    const sleeveState = (allocator?.sleeves ?? {}) as Record<string, Row>;
    const valueBySleeve = new Map<string, number>();
    for (const p of [...positions, ...shadowPositions]) {
      valueBySleeve.set(p.sleeve, (valueBySleeve.get(p.sleeve) ?? 0) + p.marketValue);
    }
    const pnlBySleeve = new Map<string, Row>();
    for (const row of all(db, "SELECT sleeve, book, COUNT(*) AS n, SUM(pnl) AS pnl, SUM(pnl > 0) AS wins FROM closed_trades GROUP BY sleeve, book")) {
      pnlBySleeve.set(`${str(row.sleeve)}:${str(row.book)}`, row);
    }
    const sleeveNames = ["core", ...Object.keys(sleeveState)];
    const sleeves = sleeveNames.map((name) => {
      const state = sleeveState[name];
      const book = name === "core" ? "main" : str(state?.book) || "main";
      const stats = pnlBySleeve.get(`${name}:${book}`);
      const trades = num(stats?.n);
      return {
        name,
        book,
        targetWeight: name === "core" ? null : num(state?.weight),
        value: valueBySleeve.get(name) ?? 0,
        closedTrades: trades,
        winRate: trades > 0 ? (num(stats?.wins) / trades) * 100 : null,
        realizedPnl: num(stats?.pnl),
        note:
          name === "core"
            ? "Capital the active strategies are not using rides the market index"
            : str(state?.note)
      };
    });

    const curveRows = all(db, "SELECT ts, equity FROM equity_curve WHERE book = 'main' ORDER BY ts");
    const equityCurve = downsample(curveRows, 400).map((row) => ({ timestamp: iso(row.ts) ?? "", value: num(row.equity) }));

    const decisions = all(db, "SELECT id, ts, sleeve, symbol, action, detail FROM decisions ORDER BY id DESC LIMIT 60").map((row) => ({
      id: num(row.id),
      at: iso(row.ts),
      sleeve: str(row.sleeve),
      symbol: str(row.symbol) || null,
      action: str(row.action),
      detail: str(row.detail)
    }));

    const watchlist = all(db, "SELECT * FROM quotes ORDER BY symbol").map((row) => {
      const signals = json<Row>(row.signals_json, {});
      const price = num(row.price);
      const prev = numOrNull(row.prev_close);
      return {
        symbol: str(row.symbol),
        name: str(row.name) || null,
        price,
        changePct: prev && prev > 0 ? (price / prev - 1) * 100 : null,
        verdict: str(signals.verdict) || "Not reviewed yet",
        reviewedAt: iso(signals.reviewed_ts) ?? iso(row.ts),
        rsi2: numOrNull(signals.rsi2),
        momentumPct: numOrNull(signals.momentum) === null ? null : num(signals.momentum) * 100,
        momentumRank: numOrNull(signals.momentum_rank),
        aboveTrend: Boolean(signals.above_trend),
        newsScore: numOrNull(signals.news)
      };
    });

    const closedTrades = all(db, "SELECT * FROM closed_trades ORDER BY exit_ts DESC LIMIT 40").map((row) => ({
      id: num(row.id),
      symbol: str(row.symbol),
      sleeve: str(row.sleeve),
      book: str(row.book),
      quantity: num(row.qty),
      entryPrice: num(row.entry_price),
      exitPrice: num(row.exit_price),
      pnl: num(row.pnl),
      pnlPct: num(row.pnl_pct) * 100,
      openedAt: iso(row.entry_ts),
      closedAt: iso(row.exit_ts),
      reason: str(row.exit_reason)
    }));

    const news = all(db, "SELECT symbol, title, link, sentiment, published_ts, fetched_ts FROM news ORDER BY COALESCE(published_ts, fetched_ts) DESC LIMIT 25").map((row) => ({
      symbol: str(row.symbol),
      title: str(row.title),
      link: str(row.link) || null,
      sentiment: numOrNull(row.sentiment),
      publishedAt: iso(row.published_ts) ?? iso(row.fetched_ts)
    }));

    const review = kv(db, "last_review");
    const regime = kv(db, "regime");
    return {
      available: true,
      generatedAt: new Date().toISOString(),
      databasePath: file,
      agent: agentStatus(kv(db, "heartbeat"), 600),
      lastReviewAt: iso(review?.ts),
      symbolsReviewed: num(review?.symbols),
      regime: regime ? (regime.risk_on ? "risk-on" : "risk-off") : null,
      account: {
        equity,
        cash,
        startingCash,
        positionsValue,
        totalReturn: equity - startingCash,
        totalReturnPct: startingCash > 0 ? (equity / startingCash - 1) * 100 : 0,
        dayChange: dayStart ? equity - dayStart : 0,
        dayChangePct: dayStart ? (equity / dayStart - 1) * 100 : 0,
        realizedPnl: num(closed.pnl),
        closedTrades: closedCount,
        winRate: closedCount > 0 ? (num(closed.wins) / closedCount) * 100 : 0
      },
      sleeves,
      positions,
      shadowPositions,
      equityCurve,
      decisions,
      watchlist,
      closedTrades,
      news
    };
  });
}

// ---------------------------------------------------------------- follow

export function getFollowPayload() {
  const file = followDatabasePath();
  const empty = {
    available: false as boolean,
    generatedAt: new Date().toISOString(),
    databasePath: file,
    agent: agentStatus(null, 0),
    lastAccountReviewAt: null as string | null,
    lastTradeCheckAt: null as string | null,
    reviewSummary: null as null | { reviewed: number; bots: number; following: number },
    account: null as null | Record<string, number>,
    accounts: [] as Array<Record<string, unknown>>,
    positions: [] as Array<Record<string, unknown>>,
    signals: [] as Array<Record<string, unknown>>,
    reviews: [] as Array<Record<string, unknown>>,
    closedTrades: [] as Array<Record<string, unknown>>,
    equityCurve: [] as Array<{ timestamp: string; value: number }>
  };

  return withDb(file, empty, (db) => {
    const account = all(db, "SELECT cash, starting_cash FROM account")[0];
    if (!account) {
      return empty;
    }
    const positions = all(db, "SELECT p.*, a.name AS account_name FROM positions p LEFT JOIN accounts a ON a.wallet = p.wallet ORDER BY opened_ts DESC").map((row) => {
      const qty = num(row.qty);
      const avg = num(row.avg_price);
      const last = numOrNull(row.last_price) ?? avg;
      return {
        tokenId: str(row.token_id),
        title: str(row.title),
        outcome: str(row.outcome),
        slug: str(row.slug) || null,
        followedAccount: str(row.account_name) || str(row.wallet).slice(0, 10),
        quantity: qty,
        avgPrice: avg,
        theirPrice: numOrNull(row.their_price),
        lastPrice: last,
        marketValue: qty * last,
        unrealizedPnl: qty * (last - avg),
        openedAt: iso(row.opened_ts),
        markedAt: iso(row.marked_ts)
      };
    });
    const cash = num(account.cash);
    const startingCash = num(account.starting_cash);
    const positionsValue = positions.reduce((sum, p) => sum + p.marketValue, 0);
    const equity = cash + positionsValue;
    const closed = all(db, "SELECT COUNT(*) AS n, COALESCE(SUM(pnl), 0) AS pnl, COALESCE(SUM(pnl > 0), 0) AS wins FROM closed_trades")[0] ?? {};
    const closedCount = num(closed.n);

    const copyStats = new Map<string, Row>();
    for (const row of all(db, "SELECT wallet, COUNT(*) AS n, SUM(pnl) AS pnl FROM closed_trades GROUP BY wallet")) {
      copyStats.set(str(row.wallet), row);
    }
    const accounts = all(db, "SELECT * FROM accounts ORDER BY followed DESC, pnl_month DESC").map((row) => {
      const verdict = json<Row>(row.verdict_json, {});
      const pnl = num(row.pnl_month);
      const volume = num(row.volume_month);
      const stats = copyStats.get(str(row.wallet));
      return {
        wallet: str(row.wallet),
        name: str(row.name) || str(row.wallet).slice(0, 10),
        profileUrl: `https://polymarket.com/profile/${str(row.wallet)}`,
        pnlMonth: pnl,
        volumeMonth: volume,
        pnlAllTime: numOrNull(row.pnl_all),
        edgePct: volume > 0 ? (pnl / volume) * 100 : null,
        botScore: num(row.bot_score),
        botLabel: str(row.bot_label),
        style: str(row.style),
        evidence: Array.isArray(verdict.reasons) ? (verdict.reasons as unknown[]).map(str) : [],
        tradesPerDay: numOrNull(verdict.trades_per_day),
        followed: num(row.followed) === 1,
        followReason: str(row.follow_reason),
        reviewedAt: iso(row.reviewed_ts),
        lastTradeAt: iso(row.last_trade_ts),
        copiedTrades: num(stats?.n),
        copiedPnl: num(stats?.pnl)
      };
    });

    const signals = all(db, "SELECT s.*, a.name AS account_name FROM signals s LEFT JOIN accounts a ON a.wallet = s.wallet WHERE s.decision != 'ignored' ORDER BY s.id DESC LIMIT 60").map((row) => ({
      id: num(row.id),
      account: str(row.account_name) || str(row.wallet).slice(0, 10),
      seenAt: iso(row.seen_ts),
      tradedAt: iso(row.trade_ts),
      side: str(row.side),
      title: str(row.title),
      outcome: str(row.outcome),
      price: num(row.price),
      usd: num(row.usd),
      decision: str(row.decision),
      reason: str(row.decision_reason)
    }));

    const reviews = all(db, "SELECT id, ts, kind, detail FROM reviews WHERE kind IN ('summary', 'error') ORDER BY id DESC LIMIT 20").map((row) => ({
      id: num(row.id),
      at: iso(row.ts),
      kind: str(row.kind),
      detail: str(row.detail)
    }));

    const closedTrades = all(db, "SELECT c.*, a.name AS account_name FROM closed_trades c LEFT JOIN accounts a ON a.wallet = c.wallet ORDER BY exit_ts DESC LIMIT 40").map((row) => ({
      id: num(row.id),
      title: str(row.title),
      outcome: str(row.outcome),
      followedAccount: str(row.account_name) || str(row.wallet).slice(0, 10),
      entryPrice: num(row.entry_price),
      exitPrice: num(row.exit_price),
      pnl: num(row.pnl),
      pnlPct: num(row.pnl_pct) * 100,
      closedAt: iso(row.exit_ts),
      reason: str(row.exit_reason)
    }));

    const curve = downsample(all(db, "SELECT ts, equity FROM equity_curve ORDER BY ts"), 400).map((row) => ({
      timestamp: iso(row.ts) ?? "",
      value: num(row.equity)
    }));
    const lastReview = kv(db, "last_review");
    const lastCheck = kv(db, "last_trade_check");
    return {
      available: true,
      generatedAt: new Date().toISOString(),
      databasePath: file,
      agent: agentStatus(kv(db, "heartbeat"), 300),
      lastAccountReviewAt: iso(lastReview?.ts),
      lastTradeCheckAt: iso(lastCheck?.ts),
      reviewSummary: lastReview
        ? { reviewed: num(lastReview.reviewed), bots: num(lastReview.bots), following: num(lastReview.following) }
        : null,
      account: {
        equity,
        cash,
        startingCash,
        positionsValue,
        totalReturn: equity - startingCash,
        totalReturnPct: startingCash > 0 ? (equity / startingCash - 1) * 100 : 0,
        realizedPnl: num(closed.pnl),
        closedTrades: closedCount,
        winRate: closedCount > 0 ? (num(closed.wins) / closedCount) * 100 : 0
      },
      accounts,
      positions,
      signals,
      reviews,
      closedTrades,
      equityCurve: curve
    };
  });
}

export type StocksPayload = ReturnType<typeof getStocksPayload>;
export type FollowPayload = ReturnType<typeof getFollowPayload>;
